/* XB dashboards: the one filter bar, for every page (#292 row 85).
 * Pairs with dashboards/shared/xb_look.css; pages embed both with scripts/dashboard_embed.py.
 *
 * Order of the filters: when, where, then what. They start at the left; the actions stay at the right. Each filter
 * shows its name and what is picked, a picked one has its own X, and "Clear all" shows once something is picked. At
 * 640px and under the bar is one "Filters" button with the picks as chips; the filters open as a sheet.
 *
 *   var bar = XBFilterBar.mount(rootElement, { label, hidden, filters: [...], actions: [...], onClearAll });
 *   bar.value(id)   bar.setValue(id, value)   bar.setDisabled(actionId, true)
 *
 * The same calls as mountControls in xb_dash_top.js, so a page changes one line. Mount again when options change:
 * an open phone sheet is kept, and so is the focus when it is in the bar (never taken from elsewhere on the page). A filter is
 *   { id, label, options: [{ value, label, note, group, short }], value, onChange(value),
 *     def              what "cleared" means; without it, the first option
 *     kind             "multi" (value is a list; [] = all; allLabel, plural) or "search" (placeholder)
 *     custom           { from, to, min, max, onApply(from, to) }: own dates under the list; customLabel names them
 *     disabled         why it cannot be used: it stays in view, greyed, and shows disabledLabel }
 * An action is { id, label, title, primary, onClick }; the one with id "reload" gets the reload icon.
 * Only DOM and the options it is given: no data, no network, no storage.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBFilterBar = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var FIND_AT = 8, LIST_MAX = 80, PHONE = "(max-width: 640px)";
  function esc(v) { return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function isMulti(f) { return f.kind === "multi"; }
  function defOf(f) { return isMulti(f) ? [] : f.kind === "search" ? "" : f.def !== undefined ? f.def : f.options.length ? f.options[0].value : ""; }
  function isSet(f, v) { return isMulti(f) ? v.length > 0 : String(v == null ? "" : v) !== String(defOf(f) == null ? "" : defOf(f)); }
  function words(f, v) {
    if (f.kind === "search") return v ? "\u201c" + v + "\u201d" : "";
    if (isMulti(f)) {
      var on = f.options.filter(function (o) { return v.indexOf(o.value) >= 0; });
      return !on.length ? f.allLabel || "All" : on.length === 1 ? on[0].label : on.length + " " + (f.plural || "picked");
    }
    var o = f.options.filter(function (x) { return String(x.value) === String(v); })[0];
    return o ? o.short || o.label : f.customLabel || "Pick";
  }
  // Every word typed must be in the option, in any order.
  function matches(o, needle) { var t = (o.label + " " + (o.note || "")).toLowerCase(); return needle.split(/\s+/).every(function (w) { return t.indexOf(w) >= 0; }); }

  /* Where the focus is in the bar about to be drawn again: { sel: the same control in the new bar, from, to: the caret
   * of a search box }, or null when it is elsewhere, so a bar that is drawn again never takes it. */
  function focusIn(root) {
    var a = document.activeElement;
    if (!a || a === root || !root.contains(a)) return null;
    var f = a.closest("[data-xbt-filter]"), act = a.closest("[data-xbt-action]");
    if (f) return { sel: '[data-xbt-filter="' + f.getAttribute("data-xbt-filter") + '"] ' + (a.classList.contains("fb-q") ? ".fb-q" : ".fb-b"), from: a.selectionStart, to: a.selectionEnd };
    return { sel: act ? '[data-xbt-action="' + act.getAttribute("data-xbt-action") + '"]' : a.classList.contains("fb-open") ? ".fb-open" : ".fb-b" };
  }

  function mount(root, cfg) {
    var was = root.__fb || {}, held = focusIn(root);
    if (was.destroy) was.destroy();
    var ac = new AbortController(), sig = { signal: ac.signal };
    var F = cfg.filters || [], A = cfg.actions || [], by = {}, val = {};
    F.forEach(function (f) { by[f.id] = f; val[f.id] = isMulti(f) ? (f.value || []).slice() : f.value; });
    var reload = A.filter(function (a) { return a.id === "reload"; })[0], acts = A.filter(function (a) { return a.id !== "reload"; });
    var solo = F.length <= 1, open = null, act = -1, shown = [], sheetOn = false;
    var hide = cfg.hidden || (!F.length && !acts.length);
    root.classList.toggle("fb-host", !hide);
    root.innerHTML = '<div class="fb' + (solo ? " fb-solo" : "") + '" role="group" aria-label="' + esc(cfg.label || "Filters") + '"' + (hide ? " hidden" : "") + ">" +
      '<div class="fb-phone"><button type="button" class="fb-open" aria-haspopup="dialog" aria-expanded="false"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 4h12M4.5 8h7M7 12h2" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>Filters<span class="fb-count"></span></button><div class="fb-chips"></div></div>' +
      '<div class="fb-back" hidden></div>' +
      '<div class="fb-sheet"><div class="fb-sheet-head"><strong>Filters</strong><button type="button" class="fb-done">Show results</button></div>' +
      '<div class="fb-row">' + F.map(cell).join("") + "</div>" +
      '<div class="fb-end"><button type="button" class="fb-clear">Clear all</button>' +
      acts.map(function (a) { return '<button type="button" class="fb-act' + (a.primary ? " fb-main" : "") + '" data-xbt-action="' + esc(a.id) + '" title="' + esc(a.title || "") + '">' + esc(a.label) + "</button>"; }).join("") +
      (reload ? '<button type="button" class="fb-reload" data-xbt-action="reload" title="' + esc(reload.title || "") + '"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.6-3.7M13 1.8v3h-3" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>Reload</button>' : "") +
      '</div></div><p class="sr" role="status" data-fb-say></p></div>';
    var el = root.firstElementChild, q = function (s) { return el.querySelector(s); };
    function cell(f) {
      if (f.kind === "search") return '<div class="fb-f fb-s" data-xbt-filter="' + esc(f.id) + '"><label><span class="fb-l">' + esc(f.label) + '</span><input type="search" class="fb-q" placeholder="' + esc(f.placeholder || "") + '" value="' + esc(f.value || "") + '"></label></div>';
      return '<div class="fb-f" data-xbt-filter="' + esc(f.id) + '"><button type="button" class="fb-b" aria-haspopup="dialog" aria-expanded="false"' + (f.disabled ? ' disabled title="' + esc(f.disabled) + '"' : "") + '><span class="fb-l">' + esc(f.label) + '</span><span class="fb-v"></span></button><button type="button" class="fb-x" hidden><svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7" stroke="currentColor" stroke-width="1.6"/></svg></button></div>';
    }
    function box(id) { return el.querySelector('[data-xbt-filter="' + id + '"]'); }
    function paint() {
      var n = 0, chips = "";
      F.forEach(function (f) {
        var b = box(f.id), w = words(f, val[f.id]), on = isSet(f, val[f.id]) && !f.disabled;
        if (on) { n++; chips += '<button type="button" class="fb-chip" data-clear="' + esc(f.id) + '" aria-label="Clear ' + esc(f.label.toLowerCase() + ": " + w) + '"><span>' + esc(w) + "</span>" + '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7" stroke="currentColor" stroke-width="1.6"/></svg></button>'; }
        b.classList.toggle("on", on);
        if (f.kind === "search") return;
        b.querySelector(".fb-v").textContent = f.disabled ? f.disabledLabel || w : w;
        b.querySelector(".fb-b").title = f.disabled || w;
        var x = b.querySelector(".fb-x");
        x.hidden = !on;
        x.setAttribute("aria-label", "Clear " + f.label.toLowerCase() + ": " + w);
      });
      q(".fb-chips").innerHTML = chips;
      q(".fb-count").textContent = n ? " (" + n + ")" : "";
      q(".fb-clear").hidden = !n || solo;
    }
    // A change tells the page; the page may mount the bar again (see focusIn).
    function change(id, v) {
      val[id] = v; paint();
      q("[data-fb-say]").textContent = by[id].label + ": " + (words(by[id], v) || "none");
      if (by[id].onChange) by[id].onChange(isMulti(by[id]) ? v.slice() : v);
    }
    function closePanel(back) {
      if (!open) return;
      var b = box(open), p = b && b.querySelector(".fb-panel"), id = open;
      open = null; act = -1;
      if (p) p.remove();
      if (b) { b.classList.remove("fb-openf"); b.querySelector(".fb-b").setAttribute("aria-expanded", "false"); if (back) b.querySelector(".fb-b").focus(); }
      return id;
    }
    function drawList(needle) {
      var f = by[open], p = box(open).querySelector(".fb-panel"), list = p.querySelector(".fb-list"), all = f.options.filter(function (o) { return !needle || matches(o, needle); });
      var cut = all.length > LIST_MAX ? all.slice(0, LIST_MAX) : all, g = null, h = "";
      if (isMulti(f) && !needle) h += opt({ label: f.allLabel || "All" }, 0, !val[f.id].length);
      shown = (isMulti(f) && !needle ? [{ all: true }] : []).concat(cut);
      var off = shown.length - cut.length;
      cut.forEach(function (o, i) {
        if (o.group && o.group !== g) { h += '<div class="fb-group" role="presentation">' + esc(o.group) + "</div>"; g = o.group; }
        h += opt(o, i + off, isMulti(f) ? val[f.id].indexOf(o.value) >= 0 : String(o.value) === String(val[f.id]));
      });
      list.innerHTML = h || '<div class="fb-none">Nothing matches \u201c' + esc(needle) + "\u201d.</div>";
      p.querySelector(".fb-more").textContent = all.length > cut.length ? "First " + cut.length + " of " + all.length.toLocaleString("en-SG") + ". Type to narrow." : "";
    }
    function opt(o, i, on) { return '<div class="fb-opt" role="option" id="fbo-' + i + '" data-i="' + i + '" aria-selected="' + on + '"><span class="fb-tick" aria-hidden="true">' + (on ? '<svg viewBox="0 0 12 12"><path d="M2 6.5l2.6 2.6L10 3.4" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>' : "") + "</span><span>" + esc(o.label) + (o.note ? "<small>" + esc(o.note) + "</small>" : "") + "</span></div>"; }
    function setAct(i) {
      var p = box(open).querySelector(".fb-panel"), holder = p.querySelector(".fb-find") || p.querySelector(".fb-list");
      act = shown.length ? Math.max(0, Math.min(shown.length - 1, i)) : -1;
      Array.prototype.forEach.call(p.querySelectorAll(".fb-opt"), function (n) { n.classList.toggle("act", +n.dataset.i === act); });
      var on = p.querySelector(".fb-opt.act");
      if (on) { holder.setAttribute("aria-activedescendant", on.id); on.scrollIntoView({ block: "nearest" }); } else holder.removeAttribute("aria-activedescendant");
    }
    function openPanel(id) {
      if (open === id) { closePanel(true); return; }
      closePanel();
      var f = by[id], b = box(id), p = document.createElement("div"), find = f.options.length >= FIND_AT, c = f.custom;
      open = id;
      p.className = "fb-panel"; p.setAttribute("role", "dialog"); p.setAttribute("aria-label", f.label);
      p.innerHTML = '<div class="fb-ph"><strong>' + esc(f.label) + '</strong><button type="button" class="fb-ok">Done</button></div>' +
        (find ? '<input type="text" class="fb-find" role="combobox" aria-expanded="true" aria-controls="fb-list" aria-autocomplete="list" autocomplete="off" spellcheck="false" aria-label="Find in ' + esc(f.label.toLowerCase()) + '" placeholder="Type to find">' : "") +
        '<div class="fb-list" id="fb-list" role="listbox" aria-label="' + esc(f.label) + '"' + (isMulti(f) ? ' aria-multiselectable="true"' : "") + (find ? "" : ' tabindex="0"') + "></div>" +
        '<p class="fb-more" role="status"></p>' +
        (c ? '<div class="fb-custom"><label>From<input type="date" class="fb-from" min="' + esc(c.min) + '" max="' + esc(c.max) + '" value="' + esc(c.from) + '"></label><label>To<input type="date" class="fb-to" min="' + esc(c.min) + '" max="' + esc(c.max) + '" value="' + esc(c.to) + '"></label><button type="button" class="fb-apply">Use dates</button></div>' : "");
      b.appendChild(p); b.classList.add("fb-openf"); b.querySelector(".fb-b").setAttribute("aria-expanded", "true");
      drawList("");
      if (!window.matchMedia(PHONE).matches && p.getBoundingClientRect().right > document.documentElement.clientWidth - 8) p.classList.add("fb-right");
      var at = -1; shown.forEach(function (o, i) { if (at < 0 && (o.all ? !val[id].length : isMulti(f) ? val[id].indexOf(o.value) >= 0 : String(o.value) === String(val[id]))) at = i; });
      setAct(at < 0 ? 0 : at);
      // A touch screen opens the list, not the keyboard; a tap on the box brings the keyboard.
      var first = find && !window.matchMedia("(pointer: coarse)").matches ? p.querySelector(".fb-find") : p.querySelector(".fb-list");
      if (!first.hasAttribute("tabindex") && first.className === "fb-list") first.setAttribute("tabindex", "-1");
      first.focus({ preventScroll: true });
    }
    function pick(i) {
      var o = shown[i], id = open, f = by[id];
      if (!o) return;
      if (isMulti(f)) {
        var v = o.all ? [] : val[id].indexOf(o.value) >= 0 ? val[id].filter(function (x) { return x !== o.value; }) : val[id].concat([o.value]);
        if (v.length === f.options.length) v = [];
        var find = box(id).querySelector(".fb-find");
        change(id, v);
        if (open === id) { drawList(find ? find.value.trim().toLowerCase() : ""); setAct(i); }
        return;
      }
      closePanel(true);
      if (String(o.value) !== String(val[id])) change(id, o.value);
    }
    function sheet(on, quiet) {
      if (on === sheetOn) return;
      sheetOn = on;
      el.classList.toggle("fb-sheet-on", on);
      q(".fb-back").hidden = !on; q(".fb-open").setAttribute("aria-expanded", String(on));
      var s = q(".fb-sheet");
      if (on) { s.setAttribute("role", "dialog"); s.setAttribute("aria-modal", "true"); s.setAttribute("aria-label", "Filters"); if (!quiet) { var b = s.querySelector(".fb-b:not([disabled]), .fb-q"); if (b) b.focus(); } }
      else { closePanel(); s.removeAttribute("role"); s.removeAttribute("aria-modal"); s.removeAttribute("aria-label"); if (!quiet) q(".fb-open").focus(); }
      root.__fb.sheet = on;
    }
    function clear(id) { change(id, defOf(by[id])); if (by[id].kind === "search") box(id).querySelector(".fb-q").value = ""; }

    el.addEventListener("click", function (e) {
      var b = e.target.closest("button, .fb-opt, .fb-back");
      if (!b) return;
      if (b.classList.contains("fb-opt")) { pick(+b.dataset.i); return; }
      if (b.classList.contains("fb-b")) { openPanel(b.parentNode.getAttribute("data-xbt-filter")); return; }
      if (b.classList.contains("fb-x")) { var xid = b.parentNode.getAttribute("data-xbt-filter"); closePanel(); b.parentNode.querySelector(".fb-b").focus(); clear(xid); return; }
      if (b.hasAttribute("data-clear")) { q(".fb-open").focus(); clear(b.getAttribute("data-clear")); return; }
      if (b.classList.contains("fb-open")) { sheet(true); return; }
      if (b.classList.contains("fb-done") || b.classList.contains("fb-back")) { sheet(false); return; }
      if (b.classList.contains("fb-ok")) { closePanel(true); return; }
      if (b.classList.contains("fb-apply")) {
        var from = q(".fb-from").value, to = q(".fb-to").value, c = by[open].custom;
        if (from && to && from <= to) { closePanel(true); c.onApply(from, to); }
        else q(".fb-more").textContent = "Pick a start date on or before the end date.";
        return;
      }
      if (b.classList.contains("fb-clear")) {
        closePanel();
        var first = q(".fb-b"); if (first) first.focus();   // the pressed button goes away
        if (cfg.onClearAll) { cfg.onClearAll(); return; }
        F.forEach(function (f) { if (isSet(f, val[f.id])) clear(f.id); });
        return;
      }
      var a = A.filter(function (x) { return x.id === b.getAttribute("data-xbt-action"); })[0];
      if (a && a.onClick) { sheet(false, true); a.onClick(); }
    }, sig);
    el.addEventListener("input", function (e) {
      if (e.target.classList.contains("fb-find")) { drawList(e.target.value.trim().toLowerCase()); setAct(0); }
      if (e.target.classList.contains("fb-q")) { var id = e.target.closest(".fb-f").getAttribute("data-xbt-filter"); val[id] = e.target.value; paint(); by[id].onChange(e.target.value); }
    }, sig);
    el.addEventListener("mousemove", function (e) { var o = e.target.closest && e.target.closest(".fb-opt"); if (o && open && +o.dataset.i !== act) { act = +o.dataset.i; Array.prototype.forEach.call(o.parentNode.children, function (n) { n.classList.toggle("act", n === o); }); } }, sig);
    el.addEventListener("keydown", function (e) {
      var inP = open && e.target.closest(".fb-panel"), inC = inP && e.target.closest(".fb-custom, .fb-ph");
      if (e.key === "Escape" && (open || sheetOn)) { e.preventDefault(); e.stopPropagation(); if (open) closePanel(true); else sheet(false); return; }
      if (inP && !inC) {
        var step = { ArrowDown: 1, ArrowUp: -1, PageDown: 8, PageUp: -8 }[e.key];
        if (step) { e.preventDefault(); setAct(act + step); return; }
        if ((e.key === "Home" || e.key === "End") && !e.target.classList.contains("fb-find")) { e.preventDefault(); setAct(e.key === "Home" ? 0 : shown.length - 1); return; }
        if (e.key === "Enter" || (e.key === " " && !e.target.classList.contains("fb-find"))) { e.preventDefault(); pick(act); return; }
      }
      if (e.key === "ArrowDown" && e.target.classList.contains("fb-b") && !open) { e.preventDefault(); openPanel(e.target.parentNode.getAttribute("data-xbt-filter")); return; }
      if (e.key === "Tab" && sheetOn && !open) {
        var list = Array.prototype.filter.call(q(".fb-sheet").querySelectorAll("button, input"), function (n) { return !n.disabled && n.getClientRects().length; });
        if (e.shiftKey && document.activeElement === list[0]) { e.preventDefault(); list[list.length - 1].focus(); }
        else if (!e.shiftKey && document.activeElement === list[list.length - 1]) { e.preventDefault(); list[0].focus(); }
      }
    }, sig);
    el.addEventListener("focusout", function (e) { if (open && e.relatedTarget && !box(open).contains(e.relatedTarget)) closePanel(false); }, sig);
    document.addEventListener("pointerdown", function (e) { if (open && !box(open).contains(e.target)) closePanel(false); }, sig);
    var mq = window.matchMedia(PHONE);
    if (mq.addEventListener) mq.addEventListener("change", function () { if (!mq.matches) sheet(false, true); }, sig);

    root.__fb = { destroy: function () { ac.abort(); }, sheet: false };
    paint();
    if (was.sheet && mq.matches && !hide) sheet(true, true);
    var again = held && q(held.sel);
    if (again && again.getClientRects().length) {
      again.focus({ preventScroll: true });
      if (again.classList.contains("fb-q") && held.from !== null) again.setSelectionRange(held.from, held.to);
    }
    return {
      value: function (id) { return isMulti(by[id]) ? val[id].slice() : val[id]; },
      setValue: function (id, v) { if (!by[id]) return; val[id] = isMulti(by[id]) ? (v || []).slice() : v; if (by[id].kind === "search") { var i = box(id).querySelector(".fb-q"); if (i !== document.activeElement) i.value = v || ""; } paint(); },
      setDisabled: function (id, on) { var b = el.querySelector('[data-xbt-action="' + id + '"]'); if (b) b.disabled = !!on; }
    };
  }
  return { mount: mount, isSet: isSet, words: words, matches: matches, defOf: defOf };
});
