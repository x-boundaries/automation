/* X-Boundaries staff pages: the one pop-up (#292 row 276). Pairs with xb_layer.css.
 *
 * What would make a page longer opens over it instead: in the middle of a wide window, from the bottom of a phone. The part keeps its
 * own place in the page: the browser's own <dialog> is put around its content there and shown on top, so the page's presses, exports and
 * styles go on working in it, and nothing is there twice.
 *
 *   var layer = XBLayer.make({ root, boxes: "details.how-box, ...", parts: [{ is: ".sc-month", opener: function (e) { return button; }, title: function (e) { return "Oct 2026"; }, when: function () { return true; } }] });
 *   layer.sync();   after every drawing of the page, before the focus is put back: what was open is shown again, as it was
 *   layer.shut();   shuts the open one. layer.shut(true) before the page goes on to another one: its own entry in the history becomes that page's, so Back
 *                   leads to the page the pop-up stood on
 *
 * boxes: closed <details> of the page: their line opens them as a pop-up, named by it or by its data-title; only their words are read, nothing is drawn again.
 * parts: what the page itself draws once its opener was pressed (an order, a month, a product). It is there: the pop-up opens. A close
 *   presses the opener again, so the page's own state is the only one. when() false: the part stays in its place, for example beside its list.
 * One at a time: a part or a box inside an open pop-up opens in it, in its own place.
 * Esc, the Close button, a press beside it and the Back button shut it. The focus goes to its Close button and returns to what was pressed.
 * No data, no network, no storage. Tests: tests/test_xb_layer.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBLayer = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var IN = ".xb-layer", MARK = "xbLayer", TITLE = "xbLayerTitle";

  function make(o) {
    var doc = o.root.ownerDocument, win = doc.defaultView, open = null;      // { host, dialog, body, title, box: its words and place, part }
    var all = function (sel) { return Array.prototype.filter.call(o.root.querySelectorAll(sel), function (e) { return !e.closest(IN); }); };
    var words = function (e) { return e.textContent.replace(/\s+/g, " ").trim(); };
    var lineOf = function (box) { return box.querySelector(":scope > summary"); };

    // ---- Back shuts it: the open pop-up has an entry of its own in the browser's history. A page in a sandbox may have none.
    function ours() { try { return !!(win.history.state && win.history.state[MARK]); } catch (e) { return false; } }
    function enter() { var s = {}; s[MARK] = true; try { if (!ours()) win.history.pushState(s, ""); } catch (e) { /* no history: the other ways to shut it stay */ } }
    win.addEventListener("popstate", function () { if (open && !ours()) leave(); });

    function show(host, title, more, still) {
      var d = doc.createElement("dialog");
      d.className = "xb-layer" + (still ? " still" : ""); d.setAttribute("closedby", "any"); d.setAttribute("aria-labelledby", TITLE);
      d.innerHTML = '<div class="xb-layer-head"><h2 id="' + TITLE + '"></h2><button type="button" class="xb-layer-x">Close</button></div><div class="xb-layer-body"></div>';
      d.querySelector("h2").textContent = title;
      open = Object.assign({ host: host, dialog: d, body: d.lastChild, title: title }, more);
      host.classList.add("xb-layered");
      fill(); host.appendChild(d);
      if (host.tagName === "DETAILS") host.open = true;
      d.querySelector(".xb-layer-x").addEventListener("click", shut);
      d.addEventListener("cancel", function (e) { if (e.target === d) { e.preventDefault(); shut(); } });
      if (!("closedBy" in d)) beside(d);
      open.body.addEventListener("scroll", function () { if (open && open.dialog === d) open.top = open.body.scrollTop; });     // the page's next drawing takes the box away before sync()
      d.showModal(); d.querySelector(".xb-layer-x").focus({ preventScroll: true });
    }
    // Whatever the page added to the part after it was shown goes in too.
    function fill() {
      Array.prototype.slice.call(open.host.childNodes).forEach(function (n) { if (n !== open.dialog && n.nodeName !== "SUMMARY") open.body.appendChild(n); });
    }
    // For a browser without closedby: the press and the release are both outside, so marking text up to the edge shuts nothing.
    function beside(d) {
      var out = function (e) { var r = d.getBoundingClientRect(); return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom; }, down = false;
      d.addEventListener("pointerdown", function (e) { down = out(e); });
      d.addEventListener("pointerup", function (e) { if (down && out(e)) shut(); });
    }
    // The part as it was, without its pop-up. The focus is on what opened it before that is pressed again, so it stays there.
    function leave() {
      var was = open, e;
      open = null;
      was.dialog.close();
      while (was.body.firstChild) was.host.appendChild(was.body.firstChild);
      was.dialog.remove(); was.host.classList.remove("xb-layered");
      if (was.part) { e = was.part.opener(was.host); if (e) { e.focus({ preventScroll: true }); e.click(); } return; }
      was.host.open = false; lineOf(was.host).focus({ preventScroll: true });
    }
    function shut(moving) {
      if (!open) return;
      leave();
      if (moving === true) unmark(); else if (ours()) win.history.back();
    }
    function unmark() { try { if (ours()) win.history.replaceState(null, ""); } catch (e) { /* no history */ } }

    function boxAt(b) { return all(o.boxes).filter(function (x) { return words(lineOf(x)) === b.words; })[b.at] || null; }
    function openBox(box, still) {
      var name = words(lineOf(box)), same = all(o.boxes).filter(function (x) { return words(lineOf(x)) === name; });
      show(box, lineOf(box).getAttribute("data-title") || name, { box: { words: name, at: same.indexOf(box) } }, still);
    }
    // The part the page shows now: the outermost one, for a month's part can hold an order's.
    function partNow() {
      var got = null;
      (o.parts || []).forEach(function (p) {
        if (p.when && !p.when()) return;
        all(p.is).forEach(function (e) { if (!got || e.contains(got.host)) got = { host: e, part: p }; });
      });
      return got;
    }
    function sync() {
      if (open && open.host.isConnected) { fill(); return; }
      var was = open, now, top = was && was.top || 0;
      open = null;
      if (was && was.box && (now = boxAt(was.box))) openBox(now, true);
      else if ((now = partNow())) { enter(); show(now.host, now.part.title(now.host), { part: now.part }, !!was); }
      else if (was && ours()) win.history.back();     // it went with its part, so Back has nothing of it left to shut
      if (open && was) { open.top = top; open.body.scrollTop = top; }
    }

    o.root.addEventListener("click", function (e) {
      var line = e.target.closest ? e.target.closest("summary") : null, box = line && line.parentNode;
      if (!box || box.closest(IN) || !box.matches(o.boxes) || e.target.closest("a[href]")) return;
      e.preventDefault(); enter(); openBox(box, false);
    });
    return { sync: sync, shut: shut };
  }
  return { make: make };
});
