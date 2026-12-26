/* XB Performance Hub: the reader's place on the page, and the menu that follows the scroll (#292 rows 163 and 164).
 * Pairs with hub_place.css. The page draws its view again on every press; everything about where the reader is lives here.
 *
 * make({ view, band, tabs, bar, root, settle, pages, now, onPick }) -> { hold, after, open, show, setTabs, look }
 *   view: the page's main part. band, tabs, bar: the navy band with the page tabs, the row of sub-tabs, the filter bar.
 *   settle(): run after a drawing, before anything is measured (the tables' widths, XBHubFit).
 *   pages(): [{ id, label, subs: [{ id, label }] }]; now(): { page, sub }; onPick(page, sub): for the Menu button.
 *
 * hold(draw): draws again and leaves the pressed thing where it was on the screen, with the keyboard focus on it, also when
 *   what is above or below it changes height. A table scrolled in its own box keeps that place too. When the page gets too
 *   short for it, room is added at its end, and taken away again as the reader scrolls up. After a press in the menu, or
 *   when the pressed thing is no longer there, the page stays and the focus goes to nothing else.
 * after(draw): hold for a box that draws when it is left. Pressing something else is what leaves it, so the drawing waits
 *   until that press has done its work: a thing that is replaced under the pointer never hears its own click.
 * open(draw): another page or sub-tab: it starts at its top.
 * show(e, hidden): brings a part of the view right under the menu (a jump link); with hidden, only when it is not on the screen.
 * setTabs(html): the sub-tabs, written only when they change, with the current one in view sideways. Never up or down:
 *   scrollIntoView did that on every press, and it is what threw the reader to the top.
 *
 * The menu: the page tabs, the sub-tabs and the filter bar stop under each other at the top of the window, and the band's
 * title line scrolls away. On a phone, or where the three rows would take more than a quarter of the window, one Menu button
 * stands there in their place and opens a list of every page. Filters that stand in several rows (a zoomed laptop, half a
 * screen) would still take more than that under it: then they scroll away too, and a Filters button beside Menu brings
 * them to where the reader is. --bar-h on the root element is the height of what stays.
 *
 * answers(clock) -> { say(text, level), html(esc) }: the page's answer to a press ("Saved"), for .hub-said. It stands at the
 *   window's end for SAID seconds in all, however often the page is drawn again. After that a good answer is gone with the next
 *   drawing. What went wrong stays in its panel, to be read. clock(): now, in ms.
 */
(function (root) {
  "use strict";
  var PHONE = 640, SHARE = 0.25, GAP = 8, ONE_ROW = 60, SAID = 12;
  // Which menu follows the scroll. rows: the height of the three rows together.
  function menuKind(width, height, rows) { return width <= PHONE || rows > height * SHARE ? "button" : "rows"; }
  /* Where the page scrolls to, and the room its end needs for that. want: the scroll that leaves the pressed thing in its
   * place; max: how far the page scrolls by itself, below 0 when it does not fill the window; start: the scroll with the view right under the menu.
   * loose: nothing in the view was pressed (a filter, a late file), or it is gone. Then only the menu has to stay where it
   * is: a page that is now too short shows its end, and needs room only for the menu. */
  function scrollFor(want, max, start, loose) {
    if (loose) want = Math.min(want, Math.max(max, start));
    want = Math.max(0, want);
    return { y: want, room: want && Math.max(0, Math.ceil(want - max)) };
  }

  function answers(clock) {
    var text = "", level = "", at = 0;
    return { say: function (t, l) { text = t; level = l || ""; at = clock(); }, html: function (esc) {
      var age = (clock() - at) / 1000;                           // the animation goes on where it was, so it does not start again
      if (age >= SAID && level === "ok") text = "";
      return text ? '<p class="banner small' + (level === "crit" || level === "ok" ? " " + level : "") + '" style="animation-delay: -' + age.toFixed(1) + 's !important">' + esc(text) + "</p>" : "";
    } };
  }

  function make(o) {
    var doc = o.view.ownerDocument, win = doc.defaultView, page = o.view.parentElement;
    var pressed = null, down = false, waiting = null, holding = false, opened = false, room = 0, kind = "", lastTabs = null, stuckAt = 0, barH = 0, queued = false, called = false, picking = false;
    var each = function (l, f) { return Array.prototype.map.call(l, f); };
    var shown = function (e) { return e.getClientRects().length > 0; };
    var topOf = function (e) { return e.getBoundingClientRect().top; };

    // ---- The reader's place
    // Known by its tag and its data- attributes (data-openi="..."), and by its place when several have the same.
    function mark(x) { return x.tagName + (x.tagName === "SUMMARY" ? "|" + x.textContent : "") + Array.prototype.filter.call(x.attributes, function (a) { return a.name === "id" || /^data-(?!kit$|ti$|tsort$)/.test(a.name); }).map(function (a) { return a.name + "=" + a.value; }).sort().join("|"); }
    function finder(e) {
      if (!e || e === o.view || !o.view.contains(e)) return null;
      var key = mark(e), tag = e.tagName;
      var alike = function () { return Array.prototype.filter.call(o.view.querySelectorAll(tag), function (x) { return mark(x) === key; }); };
      var at = key === tag ? -1 : alike().indexOf(e);
      return function () { return e.isConnected ? e : at < 0 ? null : alike()[at] || null; };
    }
    function boxKey(b, i) { var t = b.querySelector("table"); return (t && (t.getAttribute("data-tkey") || t.id)) || "#" + i; }
    function boxes() { return o.view.querySelectorAll(".scroll"); }
    function boxPlaces() { var m = {}; each(boxes(), function (b, i) { if (b.scrollTop || b.scrollLeft) m[boxKey(b, i)] = [b.scrollLeft, b.scrollTop]; }); return m; }
    function setRoom(px) { if (px !== room) { room = px; page.style.paddingBottom = px ? px + "px" : ""; } }
    // scrollHeight is never less than the window, so a page that does not fill it is measured by its own end.
    function maxScroll() { var over = doc.documentElement.scrollHeight - win.innerHeight; return (over > 0 ? over : page.getBoundingClientRect().bottom + win.scrollY - win.innerHeight) - room; }
    function scrollTo(y) { win.scrollTo({ left: win.scrollX, top: y, behavior: "instant" }); }
    function place(want, loose) {
      var s = scrollFor(want, maxScroll(), win.scrollY + topOf(o.view) - barH, loose);
      setRoom(s.room); scrollTo(s.y);
    }
    // Twice: a table's title that stands at the menu's edge moves only once the table itself has left it.
    function putBack(e, was) {
      var box = e.closest(".scroll");
      for (var i = 0; i < 2; i++) {
        var r = e.getBoundingClientRect();
        if (box) { box.scrollLeft += r.left - was.left; box.scrollTop += r.top - was.top; }
        place(win.scrollY + topOf(e) - was.top, false);
      }
    }
    function hold(draw) {
      if (holding) return draw();
      var focus = doc.activeElement, e = pressed || focus, find = finder(e), findFocus = finder(focus);
      var was = find && shown(e) ? e.getBoundingClientRect() : null, y = win.scrollY, keep = boxPlaces();
      holding = true;
      try {
        draw();
        look(); if (o.settle) o.settle();
        each(boxes(), function (b, i) { var p = keep[boxKey(b, i)]; if (p) { b.scrollLeft = p[0]; b.scrollTop = p[1]; } });
        var to = findFocus && findFocus();
        if (to && to !== doc.activeElement) to.focus({ preventScroll: true });
        var again = was && find();
        if (again && again !== e && e.tagName === "SUMMARY") again.parentNode.open = e.parentNode.open;   // the part in use stays open, or shut
        if (again && shown(again)) putBack(again, was); else place(y, true);
      } finally { holding = false; }
    }
    function after(draw) { if (down) waiting = draw; else hold(draw); }
    function open(draw) {
      holding = opened = true;
      try { draw(); look(); if (o.settle) o.settle(); setRoom(0); scrollTo(0); } finally { holding = false; }
    }
    function show(e, hidden) {
      var r = e.getBoundingClientRect();
      if (hidden && r.top >= barH && r.bottom <= win.innerHeight) return;
      opened = true; scrollTo(win.scrollY + r.top - barH - GAP);
    }

    // What was pressed, for as long as its own press lasts. A drawing that comes later goes by the focus.
    function press(ev) {
      var t = ev.target;
      if (!t.closest) return;
      pressed = t.closest("button, a[href], summary, th, input, select, textarea, tr[tabindex], [role=option]") || t;
      opened = false; picking = o.bar.contains(t);
      var mine = pressed;
      setTimeout(function () { if (pressed === mine) pressed = null; }, 0);
      // A part that opens or closes by itself draws nothing, but a page that gets shorter would move it.
      if (mine.tagName === "SUMMARY" && page.contains(mine)) {
        var was = topOf(mine);
        requestAnimationFrame(function () { if (!opened && mine.isConnected && Math.abs(topOf(mine) - was) > 0.5) place(win.scrollY + topOf(mine) - was, false); });
      }
    }
    ["click", "input", "change"].forEach(function (n) { doc.addEventListener(n, press, true); });
    // The mouse button, or the finger that a phone reports as one. The click comes in the same step as the release: what waits
    // is drawn right after it, while the pressed thing is still known. A drag, a right press or a key ends the press as well.
    doc.addEventListener("mousedown", function () { down = true; }, true);
    ["mouseup", "dragend", "contextmenu", "keydown"].forEach(function (n) { doc.addEventListener(n, function () {
      down = false;
      if (waiting) setTimeout(function () { var draw = waiting; waiting = null; if (draw) hold(draw); }, 0);
    }, true); });
    // With the keyboard: what gets the focus never stays behind the menu, or behind a table's titles that stand under it.
    o.view.addEventListener("focusin", function (ev) {
      var e = ev.target;
      if (holding || e === o.view || !e.matches(":focus-visible")) return;
      var r = e.getBoundingClientRect(), body = e.closest("tbody"), head = body && body.parentNode.tHead, top = barH;
      var th = head && head.rows.length ? head.rows[head.rows.length - 1].cells[0] : null;
      if (th && getComputedStyle(th).position === "sticky" && !e.closest(".scroll.wide")) top += head.offsetHeight;
      if (r.top < top - 1 && r.height < win.innerHeight - top) win.scrollBy({ top: r.top - top - GAP, behavior: "instant" });
    });

    // ---- The menu
    var menu = menuButton(doc, { pages: o.pages, now: o.now, onPick: function (p, s) { o.onPick(p, s); o.view.focus({ preventScroll: true }); }, onFilters: function () {
      called = !called; look();
      var first = called && Array.prototype.filter.call(o.bar.querySelectorAll("button:not(:disabled), input:not(:disabled)"), shown)[0]; if (first) first.focus({ preventScroll: true });
    } });
    page.insertBefore(menu.host, page.firstChild);
    function look() {
      queued = false;
      var strip = o.band.querySelector(".xbt-tabs"), h = function (e) { return e && shown(e) ? e.getBoundingClientRect().height : 0; };
      if (!strip || !shown(strip)) return;                       // the page is not up yet
      var up = strip.getBoundingClientRect().top - topOf(o.band), one = h(strip), two = h(o.tabs), three = h(o.bar);
      kind = menuKind(doc.documentElement.clientWidth, win.innerHeight, one + two + three);
      o.root.classList.remove("hub-away");
      var rows = kind === "rows", sticks = three > 0 && getComputedStyle(o.bar).position === "sticky";
      var beside = !rows && sticks && doc.documentElement.clientWidth <= PHONE;   // one row: the button stands in front of the filters
      o.root.classList.toggle("hub-rows", rows);
      o.root.classList.toggle("hub-beside", beside);
      stuckAt = rows ? one + two : beside ? 0 : menu.height();
      var count = o.bar.querySelector(".fb-count"), tall = !rows && !beside && sticks && three > ONE_ROW && stuckAt + three > win.innerHeight * SHARE;
      // called: the reader pressed Filters, or is picking in them while a pick gives them one row more
      called = tall && (called || (picking && o.root.classList.contains("hub-up")));
      o.root.classList.toggle("hub-away", tall && !called);
      menu.name(); menu.filters(tall, called, count ? count.textContent : "");
      barH = stuckAt + (sticks && (!tall || called) ? three : 0);
      var set = function (n, px) { o.root.style.setProperty(n, px + "px"); };
      set("--band-up", -up); set("--tabs-at", one); set("--bar-at", stuckAt); set("--bar-h", barH); set("--menu-w", beside ? menu.width() : 0);
      follow();
    }
    // The button shows once the rows it stands for have left the window. Room at the page's end goes when it is out of sight.
    function follow() {
      if (kind === "button") {
        var last = shown(o.tabs) ? o.tabs : o.band, up = o.root.classList.contains("hub-beside") ? topOf(o.bar) <= 0 : last.getBoundingClientRect().bottom <= stuckAt;
        menu.show(up); o.root.classList.toggle("hub-up", up);
        if (called && !up && !holding) { called = false; look(); }                               // back at the top the filters stand in their own place
      } else { menu.show(false); o.root.classList.remove("hub-up"); }
      if (room && !holding) setRoom(Math.min(room, scrollFor(win.scrollY, maxScroll(), 0, false).room));
    }
    function ask() { if (!queued) { queued = true; requestAnimationFrame(look); } }
    win.addEventListener("scroll", follow, { passive: true });
    win.addEventListener("resize", ask);
    var size = new ResizeObserver(ask);
    [o.band, o.tabs, o.bar].forEach(function (e) { size.observe(e); });
    function setTabs(html) {
      if (html !== lastTabs) { lastTabs = html; o.tabs.innerHTML = html; }
      var nav = o.tabs.firstElementChild, on = nav && nav.querySelector("[aria-current]");
      if (!on) return;
      var n = nav.getBoundingClientRect(), r = on.getBoundingClientRect();
      nav.scrollLeft += Math.min(0, r.left - n.left) || Math.max(0, r.right - n.right);
    }
    look();
    return { hold: hold, after: after, open: open, show: show, setTabs: setTabs, look: look };
  }

  // The Menu button and the list it opens: every page, and the views of each, two presses away.
  function menuButton(doc, o) {
    var host = doc.createElement("div"), esc = function (s) { return String(s).replace(/[&<>"]/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); };
    host.className = "hub-menu";
    host.innerHTML = '<div class="hub-menu-at"><button type="button" class="hub-menu-b" aria-haspopup="dialog"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 4h12M2 8h12M2 12h12" fill="none" stroke="currentColor" stroke-width="1.6"/></svg><span>Menu</span><span class="hub-menu-now"></span></button><button type="button" class="hub-menu-b hub-menu-f" aria-controls="ctrls" hidden></button></div>' +
      '<dialog class="hub-menu-list" aria-label="Pages"><div class="hub-menu-head"><strong>Pages</strong><button type="button" data-menu-close>Close</button></div><nav aria-label="All pages"></nav></dialog>';
    var btn = host.querySelector(".hub-menu-b"), at = host.firstChild, more = host.querySelector(".hub-menu-f"), list = host.querySelector("dialog"), nav = host.querySelector("nav");
    function item(p, s, label, on) { return '<button type="button" data-menu-page="' + esc(p) + '"' + (s ? ' data-menu-sub="' + esc(s) + '"' : "") + (on ? ' aria-current="page"' : "") + ">" + esc(label) + "</button>"; }
    btn.addEventListener("click", function () {
      var now = o.now();
      nav.innerHTML = o.pages().map(function (p) {
        var here = p.id === now.page, subs = p.subs || [];
        return subs.length ? '<div class="hub-menu-group"><h2>' + esc(p.label) + "</h2><div>" + subs.map(function (s) { return item(p.id, s.id, s.label, here && s.id === now.sub); }).join("") + "</div></div>" : item(p.id, "", p.label, here);
      }).join("");
      list.showModal();
      var on = nav.querySelector("[aria-current]"); if (on) on.focus();
    });
    more.addEventListener("click", o.onFilters);
    list.addEventListener("click", function (e) {
      var b = e.target.closest("[data-menu-page]");
      if (b || e.target === list || e.target.closest("[data-menu-close]")) list.close();
      if (b) o.onPick(b.getAttribute("data-menu-page"), b.getAttribute("data-menu-sub") || undefined);
    });
    return { host: host,
      show: function (on) { if (at.classList.contains("on") !== on) at.classList.toggle("on", on); },
      name: function () {
        var now = o.now(), p = o.pages().filter(function (x) { return x.id === now.page; })[0], s = p && (p.subs || []).filter(function (x) { return x.id === now.sub; })[0];
        var words = p ? p.label + (s ? ": " + s.label : "") : "";
        host.querySelector(".hub-menu-now").textContent = words;
        btn.setAttribute("aria-label", "Menu" + (words ? ", now " + words : ""));
      },
      filters: function (on, open, count) { more.hidden = !on; more.textContent = "Filters" + count; more.setAttribute("aria-expanded", String(open)); },
      height: function () { return btn.offsetHeight; }, width: function () { return btn.offsetWidth; } };
  }
  var api = { make: make, answers: answers, menuKind: menuKind, scrollFor: scrollFor };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubPlace = api;
})(typeof self !== "undefined" ? self : this);
