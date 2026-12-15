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
 *   3. mountAsk       the Ask Claude panel shell: heading and one muted line on the left; the
 *                     conversation log; up to 3 starter questions; the question box; the chat bar
 *                     (Model, Reasoning, New chat, Send or Stop) on the right with a status line on
 *                     the left. It sends nothing itself: the page's Ask engine gets onSend, onStop,
 *                     onNewChat and onPick callbacks and writes the answers back with addMessage.
 *                     While it waits, it always says so: an empty answer shows an animated
 *                     "Thinking…" line (and after 10 seconds says a permission prompt may be
 *                     waiting), an answer that never came says so, and before the page is ready
 *                     an animated "Loading data…" line shows with Send off and its reason.
 *      mountAskDock   the same shell behind a chat bubble at the bottom right (owner, 9 Dec 2026).
 *                     The bubble opens the panel full screen at every width (owner, 9 Dec 2026,
 *                     like the Hub mock-up: a navy heading row with New chat and Close, the
 *                     conversation, then the question box and chat bar at the bottom). DOCK_LAYOUT
 *                     below switches to the earlier side panel (#448) in one word. Esc and the
 *                     Close button close it, and focus goes back to the bubble. The panel is
 *                     mounted once at the end of the page and is never redrawn, so the
 *                     conversation stays across the page's own page and tab changes. mountTop uses it.
 *                     Inline placement (#246, owner 12 Dec 2026): on a page that asks for it (Home), the
 *                     same panel sits in the page's own column over 640px, and at 640px and under a
 *                     sticky Ask bar at the bottom of the screen opens it full screen. The page switches
 *                     placement per page with setPlacement; there is only ever one conversation.
 *                     open({question}) puts a question in the box and never sends it: the viewer presses
 *                     Send, so no question reaches Claude without that press.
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
 * Privacy: the conversation lives in the page's memory only (it is not kept across a reload). The Model and Reasoning choice is kept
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
  // Where the open Ask Claude panel goes. "full" (owner, 9 Dec 2026): it fills the screen at every
  // width. "side": a side panel of --xbt-dock-w beside the page over 800px, full screen at 800px and
  // under (as in #448). Change this one word to switch; the CSS follows the classes set from it.
  var DOCK_LAYOUT = "full";
  var DOCK_FULL_QUERY = DOCK_LAYOUT === "side" ? "(max-width: 800px)" : "all";
  // Phone width, the same 640px as the CSS: the filter chip and sheet, and the inline Ask bar.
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
    close: "Close",
    closeLabel: "Close Ask Claude",
    barText: "Ask Claude about this page",
    barGo: "Ask",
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
    var head = '<div class="xbt-ask-head"><h2 id="' + idp + '-askHead">' + esc(cfg.heading || TEXT.askHeading) + "</h2>" +
      '<p class="xbt-muted">' + esc(cfg.subline || TEXT.askSubline) + "</p></div>";
    var newChat = '<button type="button" class="xbt-btn" data-xbt="new">New chat</button>';
    // In the docked panel New chat and Close sit on the heading's row, at the right (as in the Hub
    // mock-up); in the plain panel New chat stays in the chat bar.
    if (cfg.closeButton) {
      head = '<div class="xbt-ask-headrow">' + head + '<div class="xbt-head-acts">' + newChat +
        '<button type="button" class="xbt-btn xbt-dock-close" data-xbt="close" aria-label="' +
        esc(TEXT.closeLabel) + '">' + esc(TEXT.close) + "</button></div></div>";
    }
    return '<section class="xbt-ask" aria-labelledby="' + idp + '-askHead">' + head +
      '<p class="xbt-off" data-xbt="off" hidden>' + esc(cfg.offText || TEXT.off) + "</p>" +
      '<div class="xbt-ask-body" data-xbt="body">' +
      '<div class="xbt-log" role="log" aria-live="polite" aria-label="Conversation" data-xbt="log" hidden></div>' +
      // Shown until the page says it is ready, so an early open never looks empty.
      '<p class="xbt-wait" data-xbt="wait" role="status" hidden>' + spinHtml() + "<span>" + esc(TEXT.loading) + "</span></p>" +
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
      (cfg.closeButton ? "" : newChat) +
      '<button type="button" class="xbt-btn xbt-primary" data-xbt="send">Send</button>' +
      '<button type="button" class="xbt-btn xbt-primary" data-xbt="stop" hidden>Stop</button>' +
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

  // While the splash holds the page, the Ask Claude bubble and panel (which sit outside the page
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
        // full-screen Ask panel.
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
  // the answer still empty, it shows its meta line (the page's error), or "No answer came back".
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
          el.log.scrollTop = el.log.scrollHeight;
        }
        var h = {
          el: box,
          setText: setText,
          setMeta: function (t, warn) { pageMeta = { text: t || "", warn: !!warn }; paintMeta(); },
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
      clear: function () {
        pending.slice().forEach(function (p) { if (p.timer) clearTimeout(p.timer); p.phase = ""; });
        pending = [];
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
      // Puts a question in the box, with the cursor at its end. A draft the viewer typed stays, with the
      // question on the line after it; a later prefill swaps only the question it put there. It never
      // sends: onSend runs only when the viewer presses Send or Enter.
      prefill: function (text) {
        var q = String(text == null ? "" : text).slice(0, Q_MAX);
        if (el.input.value !== lastFill) keptDraft = el.input.value.replace(/\s+$/, "");
        var room = Q_MAX - q.length - 1;
        el.input.value = keptDraft && room > 0 ? keptDraft.slice(0, room) + "\n" + q : q;
        lastFill = el.input.value;
        var end = el.input.value.length;
        el.input.setSelectionRange(end, end);
      }
    };
    paint();
    return api;
  }

  function fabHtml(cfg, idp) {
    return '<button type="button" class="xbt-fab" data-xbt="fab" aria-haspopup="dialog" aria-expanded="false" aria-controls="' + idp + '-dock">' +
      '<svg class="xbt-fab-icon" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" focusable="false">' +
      '<path d="M4 4.5h16v11.5H10l-5 4v-4H4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>' +
      "<span>" + esc(cfg.heading || TEXT.askHeading) + "</span></button>";
  }

  // The inline placement's opener at phone width: a bar at the bottom of the screen that looks like the
  // question box with an Ask button. It is one button; its name is the box text.
  function barHtml(cfg, idp) {
    return '<div class="xbt-askbar" data-xbt="bar" hidden><button type="button" class="xbt-askbar-btn" data-xbt="barbtn" ' +
      'aria-haspopup="dialog" aria-expanded="false" aria-controls="' + idp + '-dock">' +
      '<span class="xbt-askbar-box" data-xbt="bartext">' + esc(cfg.barText || TEXT.barText) + "</span>" +
      '<span class="xbt-askbar-go" aria-hidden="true">' + esc(TEXT.barGo) + "</span></button></div>";
  }

  function focusables(el) {
    return Array.prototype.filter.call(el.querySelectorAll("a[href], button, select, textarea, input"), function (x) {
      return !x.disabled && x.tabIndex >= 0 && x.getClientRects().length > 0;
    });
  }

  // The Ask Claude shell behind a chat bubble (owner rulings, 9 Dec 2026).
  // host: where the bubble and panel are added, at the end, so they come last in the focus order
  //   (default document.body). The panel uses position: fixed, so no ancestor of host may set
  //   transform, filter or contain.
  // cfg: every mountAsk setting, plus
  //   shrink    the element that makes room for an open side panel (DOCK_LAYOUT "side" only; default
  //             document.body);
  //   placement "bubble" (default) or "inline";
  //   inline    the element the panel sits in for inline placement over 640px (the page's Ask column).
  //             The panel is moved into it, so the page must not draw over it; a page that redraws
  //             that part calls setPlacement("inline", newElement) and gets the same conversation back.
  //             It belongs inside the element the splash keeps hidden (cfg.app of mountSplash);
  //   barText   the inline Ask bar's text at phone width (default "Ask Claude about this page");
  //   onOpen(), onClose().
  // Returns the mountAsk controller plus open({question}), close(), toggle(), isOpen() (the full-screen
  // panel is open), setPlacement(placement, inline), placement(), setBarText(text), panel and bubble.
  // open({question}) fills the question box and never sends (see mountAsk prefill).
  // Mount it once per page: the conversation lives in this panel, which page and tab changes never
  // redraw. A second mount on the same page is refused, whatever its idPrefix.
  function mountAskDock(host, cfg) {
    cfg = cfg || {};
    var idp = cfg.idPrefix || "xbt";
    if (!idOk(idp)) fail("idPrefix must be a plain name");
    var docEl = document.documentElement;
    if (docEl.hasAttribute("data-xbt-ask")) fail("Ask Claude is already on this page; mount it once");
    var placement = checkPlacement(cfg.placement || "bubble", cfg.inline);
    var inlineEl = cfg.inline || null;
    host = host || document.body;
    var shrink = cfg.shrink || document.body;
    var wrap = document.createElement("div");
    wrap.className = "xbt-dock-root";
    wrap.innerHTML = fabHtml(cfg, idp) + barHtml(cfg, idp) +
      '<div class="xbt-dock" id="' + idp + '-dock" role="dialog" aria-modal="false" aria-labelledby="' + idp + '-askHead" hidden></div>';
    var fab = wrap.querySelector('[data-xbt="fab"]'), panel = wrap.querySelector(".xbt-dock");
    var bar = wrap.querySelector('[data-xbt="bar"]'), barBtn = wrap.querySelector('[data-xbt="barbtn"]');
    var ask = mountAsk(panel, Object.assign({}, cfg, { idPrefix: idp, closeButton: true }));
    var section = panel.querySelector(".xbt-ask");
    var closeBtn = panel.querySelector('[data-xbt="close"]');
    var mq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia(DOCK_FULL_QUERY) : null;
    var phoneMq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia(PHONE_QUERY) : null;
    var open = false, returnTo = null;
    docEl.setAttribute("data-xbt-ask", idp);
    shrink.classList.add("xbt-dock-shrink");
    host.appendChild(wrap);

    function checkPlacement(p, el) {
      if (p !== "bubble" && p !== "inline") fail("placement must be \"bubble\" or \"inline\"");
      if (p === "inline" && !(el && el.nodeType === 1)) fail("inline placement needs the element the panel sits in");
      return p;
    }
    // Where the panel is now: in the page's column (inline over 640px), or in the full-screen dock.
    function inColumn() { return placement === "inline" && !(phoneMq && phoneMq.matches); }
    function opener() { return placement === "inline" ? barBtn : fab; }
    // Puts the panel where the placement and width say, and shows the one opener that applies: the
    // bubble (bubble placement), the bar (inline at phone width) or none (inline in the column).
    function place() {
      var active = document.activeElement;
      var hadFocus = !!active && section.contains(active);
      if (inColumn()) {
        // The full-screen panel was open when the screen widened: it closes, and the conversation
        // (and any text in the box) moves into the column with focus.
        if (open) closeDock(true);
        if (section.parentNode !== inlineEl) inlineEl.appendChild(section);
        section.classList.add("xbt-ask-inline");
      } else {
        if (section.parentNode !== panel) panel.appendChild(section);
        section.classList.remove("xbt-ask-inline");
      }
      fab.hidden = open || placement !== "bubble";
      bar.hidden = open || inColumn() || placement !== "inline";
      if (hadFocus && !section.contains(document.activeElement)) {
        if (active.getClientRects().length) active.focus();
        else if (!open) opener().focus();
      }
    }
    if (phoneMq && phoneMq.addEventListener) phoneMq.addEventListener("change", place);

    function full() { return open && !!(mq && mq.matches); }
    // Full screen (every width while DOCK_LAYOUT is "full"): a modal dialog, so the page behind does
    // not scroll and Tab stays inside the panel. The "side" layout's side panel is not modal.
    function syncMode() {
      panel.setAttribute("aria-modal", full() ? "true" : "false");
      docEl.classList.toggle("xbt-dock-full", full());
    }
    if (mq && mq.addEventListener) mq.addEventListener("change", syncMode);

    function focusIn() {
      var input = section.querySelector('[data-xbt="input"]');
      if (input && input.getClientRects().length && !input.disabled) input.focus();
      else closeBtn.focus();
    }
    // opts: {question}: the question goes into the box, unsent (an "Ask Claude why" button). Anything
    // else (a click event from the bubble or the bar) opens the panel as it is.
    function doOpen(opts) {
      var question = opts && typeof opts.question === "string" ? opts.question : null;
      if (question !== null) ask.prefill(question);
      if (inColumn()) {
        // The panel is already on screen in the page's column: bring it into view and focus the box.
        section.scrollIntoView({ block: "nearest" });
        focusIn();
        return;
      }
      if (open) { focusIn(); return; }
      var active = document.activeElement;
      returnTo = active && active !== document.body && active !== fab && active !== barBtn ? active : null;
      open = true;
      panel.hidden = false;
      // The opener (bubble or bar) is hidden while the panel is open, so it keeps aria-expanded="false"
      // (a hidden control announces nothing); the panel's Close button is the way back.
      place();
      docEl.classList.add("xbt-dock-open");
      syncMode();
      document.addEventListener("keydown", onDocKey);
      focusIn();
      if (cfg.onOpen) cfg.onOpen();
    }
    // moving: the panel is closing because it moves into the page's column (place() handles focus).
    function closeDock(moving) {
      if (!open) return;
      open = false;
      panel.hidden = true;
      docEl.classList.remove("xbt-dock-open");
      document.removeEventListener("keydown", onDocKey);
      syncMode();
      var back = returnTo;
      returnTo = null;
      if (!moving) {
        place();
        // Focus goes back to what opened the panel: the bubble or bar, or a page control that called open().
        (back && back.isConnected && !back.disabled && back.getClientRects().length ? back : opener()).focus();
      }
      if (cfg.onClose) cfg.onClose();
    }
    function doClose() { closeDock(false); }

    // Esc closes the open panel wherever focus is (also on the page beside a side panel), unless
    // something inside handled it first (an open multi-select list stops its own Esc).
    function onDocKey(ev) {
      if (ev.key === "Escape" && open && !ev.isComposing && !ev.defaultPrevented) { ev.preventDefault(); doClose(); }
    }

    fab.addEventListener("click", function () { doOpen(); });
    barBtn.addEventListener("click", function () { doOpen(); });
    closeBtn.addEventListener("click", doClose);
    panel.addEventListener("keydown", function (ev) {
      if (ev.key !== "Tab" || !full()) return;
      var list = focusables(panel);
      if (!list.length) return;
      var first = list[0], last = list[list.length - 1];
      if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    });

    place();

    return Object.assign({}, ask, {
      open: doOpen,
      close: doClose,
      toggle: function () { if (open) doClose(); else doOpen(); },
      isOpen: function () { return open; },
      // Per page: "inline" (Home: the page's column, or the bar on a phone) or "bubble". The panel,
      // its conversation and the text in its box move with it; nothing is redrawn.
      setPlacement: function (p, el) {
        checkPlacement(p, el || inlineEl);
        if (el) inlineEl = el;
        placement = p;
        place();
      },
      placement: function () { return placement; },
      setBarText: function (text) { wrap.querySelector('[data-xbt="bartext"]').textContent = text || TEXT.barText; },
      panel: panel,
      bubble: fab
    });
  }

  // cfg: {band, controls, ask, idPrefix}. The band and controls go into root; Ask Claude goes behind
  // the chat bubble (mountAskDock), added at the end of cfg.ask.host (default document.body), or in
  // the page's column with cfg.ask.placement "inline" and cfg.ask.inline.
  // Focus order: the band's tabs, the controls, then the page's main part, then the bubble last.
  function mountTop(root, cfg) {
    cfg = cfg || {};
    root.innerHTML = '<div class="xbt-top"><div data-xbt-slot="band"></div>' +
      (cfg.controls ? '<div data-xbt-slot="controls"></div>' : "") + "</div>";
    function slot(n) { return root.querySelector('[data-xbt-slot="' + n + '"]'); }
    return {
      band: mountBand(slot("band"), cfg.band),
      controls: cfg.controls ? mountControls(slot("controls"), Object.assign({ idPrefix: cfg.idPrefix }, cfg.controls)) : null,
      ask: cfg.ask ? mountAskDock(cfg.ask.host, Object.assign({ idPrefix: cfg.idPrefix }, cfg.ask)) : null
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
    DOCK_LAYOUT: DOCK_LAYOUT, DOCK_FULL_QUERY: DOCK_FULL_QUERY, PHONE_QUERY: PHONE_QUERY, SLOW_ANSWER_MS: SLOW_ANSWER_MS, MULTI_FIND_AT: MULTI_FIND_AT,
    TEXT: TEXT, DEFAULT_MODELS: DEFAULT_MODELS, DEFAULT_EFFORTS: DEFAULT_EFFORTS,
    esc: esc, bandHtml: bandHtml, controlsHtml: controlsHtml, orderedActions: orderedActions,
    multiSummary: multiSummary, multiNext: multiNext, chipText: chipText,
    askHtml: askHtml, askControlState: askControlState, statusLine: statusLine, limitStarters: limitStarters,
    runPreload: runPreload, makeRef: makeRef,
    mountBand: mountBand, mountControls: mountControls, mountFoot: mountFoot, mountAsk: mountAsk, mountAskDock: mountAskDock,
    mountTop: mountTop, mountSplash: mountSplash
  };
});
