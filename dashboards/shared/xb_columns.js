/* XB dashboards: what every table answers and what every column means (#292 row 85).
 * Pairs with dashboards/shared/xb_look.css; pages embed both with scripts/dashboard_embed.py.
 *
 *   var cols = XBColumns.make({ common: { "Net sales": "What the customers paid..." },
 *                               tables: { myTable: { say: "One sentence.", cols: { "Units": "..." } }, "brands*": {...} } });
 *   cols.listen(viewElement);            once: the hint on hover, keyboard focus or a tap
 *   cols.dress(viewElement, headText);   after every draw, before the tables are made sortable
 *
 * One dictionary for the hint on a column title and for the list in the table's own "How this is worked out" box,
 * so the words never differ. A table is found by data-tkey, else its id, else "top" for class top; a key that ends
 * in * covers every table whose key starts so. dress also writes ISO dates in plain words and keeps each table's
 * notes inside its box. A table with data-box="<id>" gets no box of its own: its column list goes into the dl.colmeans
 * of that box, once for each title, so one guide can serve the tables of a view. Put data-raw on whatever holds a document number, a code or a name: its text is never reworded,
 * because a number such as 2026-11 is not a date. XBColumns.dates(text) is the date part on its own.
 * Only the words it is given and the page it is handed: no data, no network, no storage.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBColumns = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  // ---- Dates in plain words: 2026-11-09 -> 9 Nov 2026, 2026-11 -> Nov 2026, one month's from and to in one.
  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function dates(s) {
    return s.replace(/(^|[^\w.\-\/])(20\d\d)-(0[1-9]|1[0-2])-([0-3]\d)(?![\w\-]|\.\w)/g, function (m, a, y, mo, d) { return a + +d + " " + MON[mo - 1] + " " + y; })
      .replace(/(^|[^\w.\-\/])(20\d\d)-(0[1-9]|1[0-2])(?![\w\-]|\.\w)/g, function (m, a, y, mo) { return a + MON[mo - 1] + " " + y; })
      .replace(/\b(\d{1,2}) ([A-Z][a-z]{2}) (20\d\d) to (\d{1,2}) \2 \3\b/g, "$1 to $4 $2 $3");
  }

  function make(words) {
    var COMMON = words.common || {}, T = words.tables || {}, open = Object.keys(T).filter(function (k) { return /\*$/.test(k); });
    function own(o, k) { return Object.prototype.hasOwnProperty.call(o, k) ? o[k] : undefined; }
    function info(key) {
      key = String(key || "");
      var star = own(T, key) ? "" : open.filter(function (k) { return key.indexOf(k.slice(0, -1)) === 0; })[0];
      return own(T, key) || (star && T[star]) || {};
    }
    // The table's own words first, then the common ones, then the page's rule for titles it cannot list (months).
    function meaning(key, label) {
      var t = info(key);
      return (t.cols && own(t.cols, label)) || own(COMMON, label) || (words.other && words.other(label, key)) || "";
    }

    // ---- The hint: hover, keyboard focus, or a tap on the title.
    var tip = null, tipFor = null;
    function show(th) {
      var m = th.getAttribute("data-mean");
      if (!m) return;
      if (!tip) { tip = document.createElement("div"); tip.id = "colTip"; tip.className = "coltip"; tip.setAttribute("role", "tooltip"); }
      // Over a pop-up only what stands in it can be seen, so there the hint stands in it, at the same place of the window.
      var over = th.closest("dialog"), sx = over ? 0 : window.scrollX, sy = over ? 0 : window.scrollY;
      (over || document.body).appendChild(tip); tip.style.position = over ? "fixed" : "";
      tip.textContent = m; tip.hidden = false; tipFor = th;
      var r = th.getBoundingClientRect(), w = tip.offsetWidth, W = document.documentElement.clientWidth;
      tip.style.left = Math.max(8, Math.min(W - w - 8, th.classList.contains("n") ? r.right - w : r.left)) + sx + "px";
      tip.style.top = (r.top - tip.offsetHeight - 6 < 0 ? r.bottom + 6 : r.top - tip.offsetHeight - 6) + sy + "px";
    }
    function hide() { if (tip) tip.hidden = true; tipFor = null; }
    function listen(view) {
      var th = function (e) { return e.target.closest ? e.target.closest("th[data-mean]") : null; };
      view.addEventListener("mouseover", function (e) { var t = th(e); if (t) { if (t !== tipFor) show(t); } else if (tipFor && !tipFor.matches(":focus-visible")) hide(); });
      view.addEventListener("mouseleave", hide);
      view.addEventListener("focusin", function (e) { var t = th(e); if (t) show(t); });
      view.addEventListener("focusout", hide);
      view.addEventListener("pointerup", function (e) { var t = th(e); if (t && e.pointerType === "touch") setTimeout(function () { show(t); }, 30); });
      document.addEventListener("keydown", function (e) { if (e.key === "Escape" && tipFor) hide(); });
      window.addEventListener("scroll", function () { if (tipFor && !tipFor.isConnected) hide(); }, true);
    }

    function plainDates(root) {
      var w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), n, list = [];
      while ((n = w.nextNode())) if (/20\d\d/.test(n.nodeValue) && !(n.parentNode.closest && n.parentNode.closest("[data-raw]"))) list.push(n);
      list.forEach(function (x) {
        var s = dates(x.nodeValue), td;
        if (s === x.nodeValue) return;
        // A cell that showed an ISO date still sorts by it.
        td = x.parentNode.closest && x.parentNode.closest("td");
        if (td && !td.hasAttribute("data-v")) { var iso = /20\d\d-\d\d(-\d\d)?/.exec(x.nodeValue); if (iso && td.textContent.trim().indexOf(iso[0]) === 0) td.setAttribute("data-v", iso[0]); }
        x.nodeValue = s;
      });
    }
    function esc(v) { return String(v).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
    function meanings(list) { return list.map(function (x) { return "<div><dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd></div>"; }).join(""); }
    // The title's own words, without the sort arrow. Read before band() puts a heading in front of them.
    function plainHead(th) { return th.textContent.replace(/\s+/g, " ").replace(/ ?[\u2191\u2193]$/, "").trim(); }
    // The heading right over a table goes into its band, in front of the first column's own name (xb_headings.css shows one of the two).
    // What stood between them, a line of text, goes into the box under the table; one that reports something (data-keep, a status) stays open.
    // null: no such heading, all stays.
    function band(t, th, wrap) {
      var lines = [], at = wrap.previousElementSibling, title;
      if (!wrap.matches(".scroll:not(.xbc-away)") || t.tHead.rows.length > 1 || !th) return null;
      while (at && at.matches("p.note, p.say, p.facts")) { if (!at.matches("[data-keep], [role=status]")) lines.unshift(at); at = at.previousElementSibling; }
      title = at && (at.matches("h3, h4") ? at : at.matches(".tbar") ? at.querySelector("h3, h4") : null);
      if (!title) return null;
      // A heading with a button beside it has a band of its own (see dress): it stays there, over the names of the columns.
      if (at.matches(".tbar.xb-title")) return lines.map(put);
      if (title.querySelector("button, .pill")) return null;
      th.innerHTML = '<span class="xb-band" data-xskip aria-hidden="true">' + esc(title.textContent.trim()) + '</span><span class="xb-own">' + th.innerHTML + "</span>";
      title.classList.add("xb-told");
      return lines.map(put);
    }
    function put(p) { p.remove(); return p.outerHTML; }
    function dress(view, headText) {
      headText = headText || plainHead;
      // One look for every section: its heading with buttons beside it is a band, the buttons at its right end, over a chart as over a table.
      Array.prototype.forEach.call(view.querySelectorAll(".tbar:has(> :is(h3, h4)):has(button, select, input)"), function (b) { b.classList.add("xb-title"); });
      Array.prototype.forEach.call(view.querySelectorAll("table:not([data-dressed])"), function (t) {
        t.setAttribute("data-dressed", "");
        var key = t.getAttribute("data-tkey") || t.id || (t.classList.contains("top") ? "top" : ""), head = t.tHead && t.tHead.rows[t.tHead.rows.length - 1], wrap = t.closest(".scroll") || t, list = [];
        if (!head) return;
        Array.prototype.forEach.call(head.cells, function (th) {
          var label = headText(th), m = meaning(key, label);
          if (!m) return;
          th.removeAttribute("title");
          th.setAttribute("data-mean", m); th.setAttribute("aria-description", m);
          if (!th.hasAttribute("tabindex")) th.setAttribute("tabindex", "0");
          list.push([label, m]);
        });
        var say = info(key).say, bar = wrap.previousElementSibling, named = bar && bar.classList.contains("tbar") && bar.querySelector("h2, h3"), aside = band(t, head.cells[0], wrap);
        if (aside) { if (say) aside.push("<p>" + esc(say) + "</p>"); }
        else if (say && named) {
          if (named.parentNode === bar) { var holder = document.createElement("div"); bar.replaceChild(holder, named); holder.appendChild(named); }
          named.insertAdjacentHTML("afterend", '<p class="say">' + esc(say) + "</p>");
        }
        else if (say) (bar && bar.classList.contains("tbar") ? bar : wrap).insertAdjacentHTML("beforebegin", '<p class="say">' + esc(say) + "</p>");
        var guide = t.getAttribute("data-box") && document.getElementById(t.getAttribute("data-box")), into = guide && guide.querySelector("dl.colmeans");
        // A table's own lines go into the box that explains it, also when another table has put the column names there.
        var tell = function (b) { if (aside && aside.length) b.querySelector("summary").insertAdjacentHTML("afterend", aside.join("")); };
        if (into) {
          tell(guide);
          var have = Array.prototype.map.call(into.querySelectorAll("dt"), function (d) { return d.textContent; });
          into.insertAdjacentHTML("beforeend", meanings(list.filter(function (x) { return have.indexOf(x[0]) < 0; })));
          return;
        }
        // The box under the table: the same words, then how it is worked out, then the notes that used to stand open.
        // Tables that stand together (Shopee and Lazada) share the one box under the last of them.
        var set = t.closest(".pair"), box = (set || wrap).nextElementSibling;
        while (box && !(box.classList.contains("how-box"))) { if (box.matches(".xb-end")) { box = box.querySelector(":scope > .how-box"); break; } if (/^(TABLE|H2|H3|SECTION)$/.test(box.tagName) || box.classList.contains("scroll") || box.classList.contains("tbar")) { box = null; break; } box = box.nextElementSibling; }
        if (box && box.querySelector("dl.colmeans")) { tell(box); return; }
        if ((list.length || (aside && aside.length)) && !box) { wrap.insertAdjacentHTML("afterend", '<details class="how-t how-box"><summary>How this is worked out</summary></details>'); box = wrap.nextElementSibling; }
        if (list.length) box.querySelector("summary").insertAdjacentHTML("afterend", '<dl class="colmeans">' + meanings(list) + "</dl>");
        if (box) tell(box);
        if (box) while (box.nextElementSibling && box.nextElementSibling.matches("ul.notes")) box.appendChild(box.nextElementSibling);
      });
      plainDates(view);
    }
    return { dress: dress, listen: listen, meaning: meaning };
  }
  return { make: make, dates: dates };
});
