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
 * them to where the reader is. Nothing else brings them: not a drawing or another size of the window after a pick (#292 row 174).
 * Only filters that are at the reader already stay when a pick gives them one row more. --bar-h on the root element is the
 * height of what stays.
 *
 * The headings (#292 row 172): while a section is on the screen, its title, its buttons and its column titles stand right under
 * the menu; then the next section's take their place. A table with its heading in its band (XBColumns, or .xb-head on Home) has only the band there. A heading in a band (its own, .xb-title, or its table's)
 * keeps the band, its size and the place of its buttons. They are a second view of what is on the page,
 * in a layer of their own: nothing in the view changes, a press there presses the real button, and a screen reader and the
 * keyboard have only the real ones. A button shows there once its own place is under the heading, so it never stands there twice. Where menu, heading and column titles would take more than HEAD
 * of the window, title and buttons share one row; and over HALF only the column titles follow. --head-h on a .scroll box is the height of the heading over it.
 *
 * A pop-up (XBLayer) stands over the page: what is pressed in it keeps its place in it, and the page behind stays where it is.
 *
 * A line that a button writes into its toolbar ("Saved: ..."; a [role=status] put into a .tbar) would move every row below it, and
 * stand where a reader who pressed the button in a heading that follows cannot see it. So it is taken out before it is painted, and
 * shows at the end of the window. data-level="ok": it goes after SAID seconds. Any other went wrong: it stays until the next press.
 *
 * answers(clock) -> { say(text, level), html(esc) }: the page's answer to a press ("Saved"), for .hub-said. It stands at the
 *   window's end for SAID seconds in all, however often the page is drawn again. After that a good answer is gone with the next
 *   drawing. What went wrong stays in its panel, to be read. clock(): now, in ms.
 */
(function (root) {
  "use strict";
  var PHONE = 640, SHARE = 0.25, GAP = 8, ONE_ROW = 60, SAID = 12, HEAD = 0.4, HALF = 0.5, LAYER = ".xb-layer-body";
  // Which menu follows the scroll. rows: the height of the three rows together.
  function menuKind(width, height, rows) { return width <= PHONE || rows > height * SHARE ? "button" : "rows"; }
  // How much of a section's heading follows. highs: its height, and in one row; titles: the height of the column titles. -> its
  // class, "" for all of it.
  function headKind(height, menu, highs, titles) {
    var rest = height * HEAD - menu - titles;
    return highs[0] <= rest ? "" : menu + highs[1] + titles <= height * HALF ? "one" : "none";
  }
  /* Where the page scrolls to, and the room its end needs for that. want: the scroll that leaves the pressed thing in its
   * place; max: how far the page scrolls by itself, below 0 when it does not fill the window; start: the scroll with the view right under the menu.
   * loose: nothing in the view was pressed (a filter, a late file), or it is gone. Then only the menu has to stay where it
   * is: a page that is now too short shows its end, and needs room only for the menu. */
  function scrollFor(want, max, start, loose) {
    if (loose) want = Math.min(want, Math.max(max, start));
    want = Math.max(0, want);
    return { y: want, room: want && Math.max(0, Math.ceil(want - max)) };
  }

  function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); }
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
    var pressed = null, down = false, waiting = null, holding = false, opened = false, room = 0, kind = "", lastTabs = null, stuckAt = 0, barH = 0, queued = false, called = false, picking = false, sticks = false, atReader = false, heads = null;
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
      var box = e.closest(".scroll"), over = e.closest(LAYER);
      if (over) { e.closest(".xb-layer-body").scrollTop += topOf(e) - was.top; return; }
      for (var i = 0; i < 2; i++) {
        var r = e.getBoundingClientRect();
        if (box) { box.scrollLeft += r.left - was.left; box.scrollTop += r.top - was.top; }
        place(win.scrollY + topOf(e) - was.top, false);
      }
    }
    // "Show all" under its list: the last row stays where it is and the first of the new ones is next. "Show fewer" there goes to the
    // list's start. The charts do the same (xb_charts.js). -> what to do once the page is drawn, or null for any other press.
    function underList(b) {
      var id = b && b.getAttribute("data-showall"), find = function () { return id && doc.getElementById(id); }, t = find();
      if (!t || !(t.compareDocumentPosition(b) & 4)) return null;                  // 4: the button comes after the table
      var rows = function () { var at = find(); return at ? Array.prototype.filter.call(at.tBodies[0].rows, function (x) { return shown(x) && !x.classList.contains("total"); }) : []; };
      var n = rows().length, was = n && rows()[n - 1].getBoundingClientRect();
      return function () {
        var now = rows(), more = now.length > n, next = now[more ? n : 0];
        if (!n || !next) return false;
        if (more) putBack(now[n - 1], was); else { var box = find().closest(".scroll") || find(), over = box.previousElementSibling; show(over && over.matches(".tbar, .xb-title") ? over : box); }
        if (!next.hasAttribute("tabindex")) { next.tabIndex = -1; next.addEventListener("blur", function () { next.removeAttribute("tabindex"); }, { once: true }); }
        next.focus({ preventScroll: true });
        return true;
      };
    }
    function hold(draw) {
      if (holding) return draw();
      var focus = doc.activeElement, e = pressed || focus, find = finder(e), findFocus = finder(focus);
      var was = find && shown(e) ? e.getBoundingClientRect() : null, y = win.scrollY, keep = boxPlaces(), goOn = underList(e);
      holding = true;
      try {
        draw();
        if (o.settle) o.settle(); look();
        each(boxes(), function (b, i) { var p = keep[boxKey(b, i)]; if (p) { b.scrollLeft = p[0]; b.scrollTop = p[1]; } });
        var to = findFocus && findFocus();
        if (to && to !== doc.activeElement) to.focus({ preventScroll: true });
        var again = was && find();
        if (again && again !== e && e.tagName === "SUMMARY") again.parentNode.open = e.parentNode.open;   // the part in use stays open, or shut
        if (goOn && goOn()) return;
        if (again && shown(again)) putBack(again, was); else place(y, true);
      } finally { holding = false; }
    }
    function after(draw) { if (down) waiting = draw; else hold(draw); }
    function open(draw) {
      holding = opened = true;
      try { draw(); if (o.settle) o.settle(); look(); setRoom(0); scrollTo(0); } finally { holding = false; }
    }
    function show(e, hidden) {
      var r = e.getBoundingClientRect(), top = barH + heads.over(e);
      if (hidden && r.top >= top && r.bottom <= win.innerHeight) return;
      opened = true; scrollTo(win.scrollY + r.top - top - GAP);
    }
    // A press in a heading that follows: the real button or column title gets the focus and the press. row: the one that is read.
    // after(the real one, as the page now has it) -> { row: the one there now, it is put in the same place, also when every row above it
    // got higher; start: where the section starts, when the press left nothing of it at the reader }. -> the real one.
    function pressReal(e, row, after) {
      var find = finder(e), was = holding, at = row && row.getBoundingClientRect();
      holding = true;                                            // the focus moves nothing
      try { e.focus({ preventScroll: true }); } finally { holding = was; }
      e = find && find();                                        // a box that was in use has drawn the page again
      if (!e) return null;
      e.click(); e = find();
      var now = after(e);
      if (now.row) putBack(now.row, at); else if (now.start) show(now.start);
      return e;
    }

    // ---- A line that a button writes into its toolbar shows at the window's end.
    var line = doc.createElement("div"), said = answers(function () { return Date.now(); }), good = false, asked = null, up = false;
    line.className = "hub-line"; line.setAttribute("role", "status"); page.appendChild(line);
    function drawLine() { line.innerHTML = said.html(esc); }
    // The answer to a press (this line, and .hub-said) at the window's end, or right over the pressed button when that stands there.
    function clear() {
      var b = asked && asked(), r = b && b.getBoundingClientRect(), other = o.view.querySelector(".hub-said > .banner");
      up = false;
      [line].concat(other || []).forEach(function (e) {
        e.style.removeProperty("--up");
        var l = e.getBoundingClientRect();
        if (r && r.bottom > l.top && r.top < l.bottom) { up = true; e.style.setProperty("--up", win.innerHeight - r.top + GAP + "px"); }
      });
    }
    function sayLine(text, level) {
      good = level === "ok"; said.say(text, level); drawLine();
      if (good) setTimeout(drawLine, SAID * 1000 + 50);
    }
    new MutationObserver(function (changes) { changes.forEach(function (c) { each(c.addedNodes, function (e) {
      if (e.nodeType !== 1 || !e.matches(":is(.tbar, .xb-end) > [role=status]") || e.closest(LAYER)) return;    // over a pop-up the line could not be seen
      var text = e.textContent, level = e.getAttribute("data-level") || "";
      e.remove(); sayLine(text, level);
    }); }); clear(); }).observe(o.view, { childList: true, subtree: true });

    // What was pressed, for as long as its own press lasts. A drawing that comes later goes by the focus.
    function press(ev) {
      var t = ev.target;
      if (!t.closest) return;
      pressed = t.closest("button, a[href], summary, th, input, select, textarea, tr[tabindex], [role=option]") || t;
      opened = false; picking = o.bar.contains(t);
      if (ev.type === "click" && !line.contains(t)) asked = finder(pressed);
      if (ev.type === "click" && !good && !line.contains(t)) sayLine("", "");   // a press on the line itself: its reference is being copied
      var mine = pressed;
      setTimeout(function () { if (pressed === mine) pressed = null; }, 0);
      // A part that opens or closes by itself draws nothing, but a page that gets shorter would move it.
      if (mine.tagName === "SUMMARY" && page.contains(mine) && !mine.closest(LAYER)) {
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
    // With the keyboard: what gets the focus never stays behind the menu, behind a heading and column titles
    // that stand under it, or behind an answer at the window's end.
    o.view.addEventListener("focusin", function (ev) {
      var e = ev.target;
      if (holding || e === o.view || e.closest(LAYER) || !e.matches(":focus-visible")) return;
      var r = e.getBoundingClientRect(), top = barH + heads.over(e), end = line.firstChild ? topOf(line) : win.innerHeight;
      if (r.height >= end - top) return;
      if (r.top < top - 1) win.scrollBy({ top: r.top - top - GAP, behavior: "instant" });
      else if (line.firstChild && r.bottom > end) win.scrollBy({ top: r.bottom - end + GAP, behavior: "instant" });
    });

    // ---- The menu
    var menu = menuButton(doc, { pages: o.pages, now: o.now, onPick: function (p, s) { o.onPick(p, s); o.view.focus({ preventScroll: true }); }, onFilters: function () {
      called = !called; look();
      var first = called && Array.prototype.filter.call(o.bar.querySelectorAll("button:not(:disabled), input:not(:disabled)"), shown)[0]; if (first) first.focus({ preventScroll: true });
    } });
    page.insertBefore(menu.host, page.firstChild);
    heads = headings(o.view, page, function () { return barH; }, pressReal);
    function look() {
      queued = false;
      var strip = o.band.querySelector(".xbt-tabs"), h = function (e) { return e && shown(e) ? e.getBoundingClientRect().height : 0; };
      if (!strip || !shown(strip)) return;                       // the page is not up yet
      var up = strip.getBoundingClientRect().top - topOf(o.band), one = h(strip), two = h(o.tabs), three = h(o.bar);
      kind = menuKind(doc.documentElement.clientWidth, win.innerHeight, one + two + three);
      o.root.classList.remove("hub-away");
      var rows = kind === "rows"; sticks = three > 0 && getComputedStyle(o.bar).position === "sticky";
      var beside = !rows && sticks && doc.documentElement.clientWidth <= PHONE;   // one row: the button stands in front of the filters
      o.root.classList.toggle("hub-rows", rows);
      o.root.classList.toggle("hub-beside", beside);
      stuckAt = rows ? one + two : beside ? 0 : menu.height();
      var count = o.bar.querySelector(".fb-count"), tall = !rows && !beside && sticks && three > ONE_ROW && stuckAt + three > win.innerHeight * SHARE;
      // called: the reader pressed Filters, or is picking in them while a pick gives them one row more. That can change the three
      // rows into the Menu button as well, so where the filters stood is known from before (follow).
      called = tall && (called || (picking && atReader));
      o.root.classList.toggle("hub-away", tall && !called);
      menu.name(); menu.filters(tall, called, count ? count.textContent : "");
      barH = stuckAt + (sticks && (!tall || called) ? three : 0);
      var set = function (n, px) { o.root.style.setProperty(n, px + "px"); };
      set("--band-up", -up); set("--tabs-at", one); set("--bar-at", stuckAt); set("--bar-h", barH); set("--menu-w", beside ? menu.width() : 0);
      heads.read(); follow();
    }
    // The button shows once the rows it stands for have left the window. Room at the page's end goes when it is out of sight.
    function follow() {
      if (kind === "button") {
        var last = shown(o.tabs) ? o.tabs : o.band, up = o.root.classList.contains("hub-beside") ? topOf(o.bar) <= 0 : last.getBoundingClientRect().bottom <= stuckAt;
        menu.show(up); o.root.classList.toggle("hub-up", up); setAtReader(up);
        if (called && !up && !holding) { called = false; look(); }                               // back at the top the filters stand in their own place
      } else { menu.show(false); o.root.classList.remove("hub-up"); setAtReader(topOf(o.bar) <= stuckAt + 1); }
      heads.follow();
      if (room && !holding) setRoom(Math.min(room, scrollFor(win.scrollY, maxScroll(), 0, false).room));
    }
    // At the reader: the filters have left their own place and follow the scroll.
    function setAtReader(left) { atReader = left && sticks && !o.root.classList.contains("hub-away"); }
    function ask() { if (!queued) { queued = true; requestAnimationFrame(look); } }
    win.addEventListener("scroll", follow, { passive: true });
    win.addEventListener("scroll", function () { if (up) clear(); }, { passive: true });
    // Who scrolls on is done picking, unless a list of the filters is open or the caret is in their search box. A key in such a list
    // is picking too: the arrow key opens it without a press.
    var inList = function (e) { return !!e && o.bar.contains(e) && !!e.closest(".fb-panel, .fb-q"); };
    win.addEventListener("scroll", function () { if (!inList(doc.activeElement)) picking = false; }, { passive: true });
    doc.addEventListener("keydown", function (ev) { if (inList(ev.target)) picking = true; }, true);
    win.addEventListener("resize", ask);
    var size = new ResizeObserver(ask);
    [o.band, o.tabs, o.bar].forEach(function (e) { size.observe(e); });
    new MutationObserver(ask).observe(o.view, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "open", "aria-pressed", "aria-disabled"] });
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

  // The headings that follow. menu(): the height of what stands at the top of the window; press(e, row, after): see pressReal.
  function headings(view, page, menu, press) {
    var doc = view.ownerDocument, win = doc.defaultView, parts = [], PAD = 8;      // PAD: hub_place.css, over the title
    var TITLE = "h1, h2, h3, details.more > summary", BUTTON = ".tbar-r button, .seg button";
    var BOX = "section, article, .split, .rtable, .wb, .xb-stack > div, .cols > div";
    var layer = doc.createElement("div"), at = doc.createElement("div");
    layer.className = "hub-heads"; layer.setAttribute("aria-hidden", "true"); at.className = "hub-heads-at"; layer.appendChild(at);
    page.insertBefore(layer, page.firstChild);
    var list = function (l) { return Array.prototype.slice.call(l); };
    var words = function (e) { return e.textContent.replace(/\s+/g, " ").trim(); };
    var rect = function (e) { return e.getBoundingClientRect(); };
    // A heading that stands in its table's band, in front of the first column's name or in its place, is read there (xb_headings.css).
    var IN_BAND = ".xb-band, .xb-head";
    function told(e) { if (e.matches(IN_BAND)) return true; var t = e.matches(".xb-told") ? e : e.matches(".tbar") && e.querySelector(".xb-told"); return !!t && win.getComputedStyle(t).position === "absolute"; }
    // A heading over its table that the page draws on the table's band, by itself or with its row (xb_headings.css): it keeps the band when it follows.
    function lit(t) { return [t, t.closest(".tbar")].some(function (e) { return e && win.getComputedStyle(e).borderLeftStyle === "solid"; }); }
    // Not what a pop-up holds, not what a closed part holds, not what an opened row or a picked line holds (that belongs to its own table or list), and not the table behind a chart.
    function shown(e) {
      var shut = e.closest("details:not([open])");
      return !e.closest(LAYER + ", .inrow, .xbc-panel, .xbc-away") && !told(e) && e.getClientRects().length > 0 && (!shut || (e.tagName === "SUMMARY" && e.parentNode === shut && !shut.parentNode.closest("details:not([open])")));
    }

    // The view, read from top to bottom: a part starts at a title, or at the next table (or its row of buttons) under the same title.
    function find() {
      var got = [], last = null;
      var start = function (title, from, box) { var band = title && title.closest(".xb-title"); last = { title: title, band: !!band, from: band && band.contains(from) ? band : from, box: box, buttons: [], table: null }; got.push(last); return last; };
      var owner = function (e) {
        if (last && !last.table && last.box.contains(e)) return last;
        for (var i = got.length - 1; i >= 0; i--) if (got[i].box.contains(e)) return start(got[i].title, e, got[i].box);
        return null;
      };
      list(view.querySelectorAll([TITLE, ".tbar", BUTTON, ".scroll > table"].join(","))).forEach(function (e) {
        if (!shown(e)) return;
        if (e.matches(TITLE)) {
          var part = e.tagName === "SUMMARY" ? e.parentNode : null;
          if (part && !part.open) return;
          start(e, e, part || e.closest(BOX) || view);
        } else if (e.tagName === "TABLE") { var own = e.tHead && e.tHead.querySelector(IN_BAND); (!(own && own.getClientRects().length) && owner(e) || start(null, e, e.parentNode)).table = e; }      // a table without a title: only its column titles follow
        else if (e.matches(".tbar")) owner(e);
        // The buttons that stand beside the title: not the ones under a chart or a table (Export to Excel).
        else if (last && !last.table && (last.band ? last.from : last.box).contains(e)) {
          last.buttons.push(e);
        }
      });
      return got;
    }
    function name(p) { return p.title ? words(p.title) : ""; }
    function headHtml(p) {
      if (!p.title) return "";
      var seg = null, html = "";
      p.buttons.forEach(function (b, i) {
        var own = b.closest(".seg");
        if (seg && own !== seg) html += "</div>";
        if (own && own !== seg) html += '<div class="seg">';
        seg = own;
        html += '<button type="button" tabindex="-1" data-n="' + i + '" class="' + esc(b.className) + '"' + ["aria-pressed", "aria-disabled", "disabled"].map(function (n) { return b.hasAttribute(n) ? " " + n + '="' + esc(b.getAttribute(n)) + '"' : ""; }).join("") + ">" + esc(words(b)) + "</button>";
      });
      return '<div class="hub-head-t"><b>' + esc(name(p)) + "</b></div>" + (html ? '<div class="hub-head-b tbar-r">' + html + (seg ? "</div>" : "") + "</div>" : "");
    }
    // Column titles that the browser cannot hold there by itself: a table in a box that scrolls sideways, and any table on a narrow window.
    function colsHtml(p) {
      var head = p.table.tHead.cloneNode(true), own = p.table.tHead.rows, sum = 0;
      var cols = list(own[own.length - 1].cells).map(function (c) { var w = rect(c).width / c.colSpan; return w ? ('<col style="width: ' + w.toFixed(2) + 'px">').repeat(c.colSpan) : ""; }).join("");
      list(head.rows).forEach(function (r, i) {
        r.style.height = rect(own[i]).height.toFixed(2) + "px";
        list(r.cells).forEach(function (c, n) {
          list(c.attributes).forEach(function (a) { if (!/^(class|colspan|rowspan|data-mean)$/.test(a.name)) c.removeAttribute(a.name); });
          if (c.hasAttribute("data-mean")) c.title = c.getAttribute("data-mean");
          c.setAttribute("data-n", i + " " + n);
          var as = getComputedStyle(own[i].cells[n]);   // a table can have its own spacing by its id
          ["padding", "textAlign", "fontSize", "whiteSpace"].forEach(function (k) { c.style[k] = as[k]; });
          list(c.querySelectorAll("[id], [tabindex]")).forEach(function (x) { x.removeAttribute("id"); x.removeAttribute("tabindex"); });
        });
      });
      sum = rect(p.table).width;
      return '<table class="' + esc(p.table.className) + '" style="width: ' + sum.toFixed(2) + 'px"><colgroup>' + cols + "</colgroup>" + head.outerHTML + "</table>";
    }
    // Written only when it changes: a button under the pointer is not replaced between press and release.
    function put(old, cls, html) {
      var e = old || at.appendChild(doc.createElement("div"));
      if (e.hubCls !== cls) { e.className = cls; e.hubCls = cls; }
      if (e.hubHtml !== html) { e.innerHTML = html; e.hubHtml = html; }
      return e;
    }
    // What a part's table lists: the title of its first column, without the arrow of a sorted one.
    function listOf(p) { var c = p.table && p.table.tHead && (p.table.tHead.querySelector(".xb-own") || p.table.tHead.querySelector("th")); return c ? words(c).replace(/[^\p{L}\p{N}]+/gu, " ").trim() : ""; }
    function strip(p) { return p.head.querySelector(".hub-head-b"); }
    function read() {
      var old = parts, x0 = rect(page).left;
      old.forEach(function (p) { var s = strip(p); p.swiped = s ? s.scrollLeft : 0; });
      parts = find();
      parts.forEach(function (p, i) {
        var was = old[i] || {}, css = getComputedStyle(p.box), b = rect(p.box), head = p.table && p.table.tHead, th = head && head.rows.length ? head.rows[0].cells[0] : null;
        p.name = name(p); p.scroll = p.table && p.table.parentNode;
        p.titles = th ? rect(head).height : 0;
        var of = th && getComputedStyle(th);
        p.own = !!th && of.position === "sticky" && of.top !== "auto" && !p.scroll.classList.contains("wide");      // the browser holds them
        p.left = b.left + parseFloat(css.borderLeftWidth) + parseFloat(css.paddingLeft); p.right = b.right - parseFloat(css.borderRightWidth) - parseFloat(css.paddingRight);
        p.head = put(was.head, "hub-head" + (p.band || p.table && p.title && lit(p.title) ? " xb-title" : ""), headHtml(p));
        p.head.style.left = p.left - x0 + "px"; p.head.style.width = p.right - p.left + "px";
        p.cols = th && !p.own ? put(was.cols, "hub-cols " + p.scroll.className.replace(/\bscroll\b/, ""), colsHtml(p)) : null;
        if (!p.cols && was.cols) was.cols.remove();
        if (p.cols) { p.cols.style.left = rect(p.scroll).left - x0 + "px"; p.cols.style.width = p.scroll.clientWidth + "px"; }
      });
      old.slice(parts.length).forEach(function (p) { p.head.remove(); if (p.cols) p.cols.remove(); });
      var kinds = ["", "one"], highs = kinds.map(function (k) {
        parts.forEach(function (p) { kinds.forEach(function (x) { if (x) p.head.classList.toggle(x, x === k); }); });
        return parts.map(function (p) { return p.head.offsetHeight; });
      });
      parts.forEach(function (p, i) {
        var mine = highs.map(function (h) { return h[i]; }), kind = p.title ? headKind(win.innerHeight, menu(), mine, p.titles) : "none";
        kinds.forEach(function (x) { if (x) p.head.classList.toggle(x, x === kind); });
        p.high = kind === "none" ? 0 : mine[kinds.indexOf(kind)];
        if (p.scroll) p.scroll.style.setProperty("--head-h", p.high + "px");
        if (old[i] && old[i].swiped && old[i].name === p.name && strip(p)) strip(p).scrollLeft = old[i].swiped;     // a swiped row of buttons stays there
      });
      // Lines beside the picked one (xb_charts.css) stop under the heading, as a table's titles do.
      list(view.querySelectorAll(".xbc-beside")).forEach(function (e) { var p = partOf(e); e.style.setProperty("--head-h", (p ? p.high : 0) + "px"); });
      follow();
    }
    // Where a part ends: at the next one below it, not beside it, or with its box.
    function endOf(i) {
      var p = parts[i], end = rect(p.box).bottom;
      for (var j = i + 1; j < parts.length; j++) if (parts[j].left < p.right - 1 && p.left < parts[j].right - 1) return Math.min(end, rect(parts[j].from).top);
      return end;
    }
    function follow() {
      var top = menu(), done = parts.map(function (p, i) {
        var end = endOf(i), y = Math.min(top, end - p.high), r = { head: p.high > 0 && rect(p.from).top < top + (p.band ? 0 : PAD - 1) && y + p.high > top, y: y };
        // Buttons that still stand in the page under the heading are not shown in it a second time.
        r.twice = r.head && strip(p) ? list(strip(p).children).filter(function (k) { var b = rect(p.buttons[(k.matches("button") ? k : k.firstChild).getAttribute("data-n")]); return (b.top + b.bottom) / 2 > y + p.high; }) : [];
        if (p.cols) {
          var last = Math.min(rect(p.scroll).bottom, rect(p.table).bottom);
          r.colsY = Math.min(top + p.high, last - p.titles);
          r.cols = rect(p.table.tHead).top < top + p.high - 0.5 && r.colsY + p.titles > top; r.left = p.scroll.scrollLeft;
        }
        return r;
      });
      parts.forEach(function (p, i) {
        var r = done[i];
        p.head.classList.toggle("on", r.head); p.head.style.top = r.y + "px";
        if (r.head && strip(p)) list(strip(p).children).forEach(function (k) { k.style.visibility = r.twice.indexOf(k) >= 0 ? "hidden" : ""; });
        if (p.cols) { p.cols.classList.toggle("on", r.cols); p.cols.style.top = r.colsY + "px"; if (r.cols) p.cols.scrollLeft = r.left; }
      });
    }
    function partOf(e) {
      for (var i = parts.length - 1; i >= 0; i--) if (parts[i].box.contains(e) && (parts[i].from.contains(e) || parts[i].from.compareDocumentPosition(e) & 4)) return parts[i];
      return null;
    }
    // How far under the menu e must stand so that nothing that follows covers it. A title takes its heading's place.
    function over(e) {
      var p = partOf(e), body = e.closest(".scroll > table > tbody");
      if (!p || e.contains(p.title)) return 0;
      return p.high + (p.table && body && p.table.contains(body) && (p.own || p.cols) ? p.titles : 0);
    }
    at.addEventListener("mousedown", function (e) { e.preventDefault(); });          // the focus goes to the real button, with the press
    at.addEventListener("click", function (e) {
      var b = e.target.closest("[data-n]"), i = b ? parts.findIndex(function (p) { return p.head.contains(b) || (p.cols && p.cols.contains(b)); }) : -1;
      if (i < 0) return;
      var p = parts[i], n = b.getAttribute("data-n").split(" "), was = name(p);
      // Only rows that are shown count: a short list may hide its other rows and not remove them. n0: the first whole one.
      var rowsOf = function (q) { return q.table ? list(q.table.rows).filter(function (r) { return r.parentNode !== q.table.tHead && r.getClientRects().length; }) : []; };
      var near = function (k) { var q = parts[k]; return endOf(k) < menu() + q.high + 2 * q.titles + PAD; };
      var under = menu() + p.high + p.titles, rows = rowsOf(p), n0 = rows.findIndex(function (r) { return rect(r).top >= under - 1; }), what = listOf(p), wasNear = near(i);
      var first = function (r) { return r ? words(r.cells[0]) : ""; }, read0 = first(rows[n0]);
      var real = press(b.tagName === "BUTTON" ? p.buttons[n[0]] : p.table.tHead.rows[n[0]].cells[n[1]], rows[n0], function (e) {
        read();
        var k = parts.findIndex(function (x) { return e && (x.buttons.indexOf(e) >= 0 || (x.table && x.table.contains(e))); });
        if (k < 0) k = parts.findIndex(function (x) { return name(x) === was; });
        if (k < 0) return {};
        var now = parts[k], left = rowsOf(now), same = listOf(now) === what, fewer = left.length < rows.length;
        // The start shows for another list under the same title, for one that got shorter without the row that is read, and for a
        // section that no longer reaches down to the reader and did before.
        if (same && left[n0] && (!fewer || first(left[n0]) === read0)) return { row: left[n0] };
        if (same && !fewer && (wasNear || !near(k))) return {};
        if (now.scroll) now.scroll.scrollTop = 0;
        return { start: now.from };
      });
      // The pressed button in sight, also when its words or the title are others now.
      parts.forEach(function (x) {
        var at = x.buttons.indexOf(real), s = at >= 0 && strip(x);
        if (!s) return;
        var to = rect(s.querySelectorAll("button")[at]), k = rect(s);
        s.scrollLeft += Math.max(0, to.right - k.right) || Math.min(0, to.left - k.left);
      });
    });
    view.addEventListener("scroll", follow, { capture: true, passive: true });      // a table's own box
    return { read: read, follow: follow, over: over };
  }

  // The Menu button and the list it opens: every page, and the views of each, two presses away.
  function menuButton(doc, o) {
    var host = doc.createElement("div");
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
  var api = { make: make, answers: answers, menuKind: menuKind, headKind: headKind, scrollFor: scrollFor };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubPlace = api;
})(typeof self !== "undefined" ? self : this);
