/* X-Boundaries staff pages: the one chart part (#292 row 214). Pairs with xb_charts.css and stands after xb_look.css.
 *
 * A page hands it rows and gets HTML back; it reads no data, adds nothing up and keeps no figures. Every text goes in as text.
 *
 * rows({ id, label, items, max, axis })     bars that lie down. axis: [{ at, text }], the most important first: a label that would
 *                                           touch one before it is left out. max: the scale ends here or at the longest bar.
 * columns({ id, label, items, axis })       bars that stand up, oldest on the left. axis(v) -> the text of a line of the scale.
 *   An item: { key, name, tip: [the figure, then what it is], segs: [{ v, c }] or none: "No figure" (why there is no bar),
 *     part: true while it still runs (striped),
 *     open: true or false when a press opens something; without it the bar cannot be pressed
 *     rows:    state: { level: "ok" | "warn" | "crit", text }, value, sub, total: true (the line that adds up),
 *              marks: [{ at, look }], look "pace" for the dotted one
 *     columns: figure (over the bar, where there is room), under: the year the bar belongs to, for every bar: it is written
 *              once, under the first name of that year that is shown, so a year never stands under a name of another one,
 *              cut: true for a line before this bar, where the figures come from another book }
 *   c is a name out of COLOURS. A bar starts at zero; a loss goes to the left, or down. A small amount keeps 3px, a zero has no bar.
 * legend([{ text, c, look }])               look: "part", "none", "line" or "pace"; without it a full box.
 * viewSwitch(id), view(id)                  the Chart / Table buttons, and which one is on. The choice stays on this device.
 * away(id)                                  the class for the .scroll box of the exact table, "" while the table shows. Behind the chart the
 *                                           table keeps its boxes, unseen and out of the reading order, so a page that reads the
 *                                           cells for a file finds the same rows either way.
 * listen(root, id, { pick(key), view(v) })  the tip, the keyboard and the presses, for everything that is ever drawn in root. The
 *                                           page draws again; a mark is found again by its data-xbc-key ("id|key").
 * ticks(low, high), money(cents)            round steps for a scale; "S$12.3k" for an axis.
 * The tip is the same for the mouse, a tap and the keyboard; it stays whole on the screen and off the Chart / Table buttons. A chart is one tab stop; the arrow keys go from mark to mark.
 * Tests: tests/test_xb_charts.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBCharts = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var COLOURS = ["mg", "jbm", "shopify", "shopee", "lazada", "other", "rest", "old"];     // the names in xb_charts.css
  var KEEP = "xb-charts-view-v1", APART = 0.16, EVERY = [1, 2, 4, 12], STEPS = [1, 2, 2.5, 5, 10];
  var MARK = "[data-xbc-key]", CHART = "[data-xbc]", views = null, tip = null, held = null;

  var SAFE = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(v) { return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) { return SAFE[c]; }); }
  function colour(c) { if (COLOURS.indexOf(c) < 0) throw new Error("no chart colour of that name"); return "--c:var(--xbc-" + c + ")"; }
  function number(v) { if (typeof v !== "number" || !isFinite(v)) throw new Error("a chart figure is not a number"); return v; }
  function pct(v) { return +(v * 100).toFixed(3) + "%"; }

  function ticks(low, high) {
    if (!(high > low)) return [0];
    var raw = (high - low) / 4, ten = Math.pow(10, Math.floor(Math.log10(raw))), step = ten * STEPS.filter(function (k) { return k * ten >= raw * 0.999; })[0], out = [];
    for (var i = Math.floor(low / step + 1e-9); i <= Math.ceil(high / step - 1e-9); i++) out.push(+(i * step).toPrecision(12) + 0);
    return out;
  }
  function money(cents) {
    var whole = Math.round(cents / 100), d = Math.abs(whole), big = d >= 1e6, t = d < 1000 ? d : big ? d / 1e6 : d / 1000;
    return (whole < 0 ? "-" : "") + "S$" + t.toLocaleString("en-SG", { maximumFractionDigits: d < 1000 ? 0 : 1 }) + (d < 1000 ? "" : big ? "m" : "k");
  }

  // What is drawn above and under zero, of an item's parts.
  function ends(item) { var e = { up: 0, down: 0 }; if (!item.none) item.segs.forEach(function (s) { if (number(s.v) > 0) e.up += s.v; else e.down += s.v; }); return e; }
  // A mark: a button when a press opens something, else a picture with a name. What the tip says stands in it, hidden.
  function mark(chart, item, first, cls, inner) {
    var press = item.open !== undefined, tag = press ? "button" : "div", how = item.state ? item.state.text : item.none;
    var said = [item.name].concat(how && item.tip.indexOf(how) < 0 ? how : [], item.tip).join(". ");
    return "<" + tag + (press ? ' type="button" aria-expanded="' + !!item.open + '"' : ' role="img"') + ' class="xbc-m ' + cls + '" data-xbc-key="' + esc(chart.id + "|" + item.key) + '" tabindex="' + (first ? 0 : -1) + '" aria-label="' + esc(said) + '">' +
      inner + '<span class="xbc-said" hidden>' + item.tip.map(function (t, i) { return i ? "<span>" + esc(t) + "</span>" : "<b>" + esc(t) + "</b>"; }).join("") + "</span></" + tag + ">";
  }
  function group(chart, cls, html) { return '<div class="' + cls + '" role="group" aria-label="' + esc(chart.label) + '" data-xbc="' + esc(chart.id) + '">' + html + "</div>"; }

  function rows(chart) {
    var low = 0, high = chart.max || 0;
    chart.items.forEach(function (it) { var e = ends(it); low = Math.min(low, e.down); high = Math.max(high, e.up); (it.marks || []).forEach(function (m) { high = Math.max(high, number(m.at)); }); });
    if (!(high > low)) high = low + 1;
    var at = function (v) { return pct((v - low) / (high - low)); }, wide = function (v) { return pct(Math.abs(v) / (high - low)); }, taken = [];
    // One side of zero: its parts beside each other, with a gap, each at least 3px.
    var side = function (it, up) {
      var segs = it.segs.filter(function (s) { return up ? s.v > 0 : s.v < 0; }), e = ends(it), sum = up ? e.up : e.down;
      return segs.length ? '<span class="xbc-side ' + (up ? "up" : "down") + '" style="' + (up ? "left:" + at(0) : "right:" + pct(1 - (0 - low) / (high - low))) + ";width:" + wide(sum) + '">' +
        segs.map(function (s) { return '<i class="xbc-bar' + (it.part ? " part" : "") + '" style="flex-grow:' + Math.abs(s.v / sum) + ";" + colour(s.c) + '"></i>'; }).join("") + "</span>" : "";
    };
    var labels = (chart.axis || []).filter(function (a) { var x = (a.at - low) / (high - low); return !taken.some(function (t) { return Math.abs(t - x) < APART; }) && taken.push(x); });
    return '<div class="xbc">' + (labels.length ? '<div class="xbc-axis" aria-hidden="true"><span>' + labels.map(function (a) { return '<i style="left:' + at(a.at) + '"' + (a.at === low ? ' class="first"' : "") + ">" + esc(a.text) + "</i>"; }).join("") + "</span></div>" : "") +
      group(chart, "xbc-rows", chart.items.map(function (it, i) {
        return mark(chart, it, !i, "xbc-row" + (it.total ? " total" : ""), '<span class="xbc-name">' + esc(it.name) + (it.state ? '<small><span class="pill ' + esc(it.state.level) + '">' + esc(it.state.text) + "</span></small>" : "") + "</span>" +
          '<span class="xbc-track"><i class="xbc-zero" style="left:' + at(0) + '"></i>' + (it.none ? '<i class="xbc-none" style="left:' + at(0) + '">' + esc(it.none) + "</i>" : side(it, true) + side(it, false)) +
          (it.marks || []).map(function (m) { return '<i class="xbc-mark' + (m.look === "pace" ? " pace" : "") + '" style="left:' + at(m.at) + '"></i>'; }).join("") + "</span>" +
          '<span class="xbc-val">' + esc(it.value) + (it.sub ? "<small>" + esc(it.sub) + "</small>" : "") + "</span>");
      }).join("")) + "</div>";
  }

  function columns(chart) {
    var all = chart.items.map(ends), best = -1, last = all.length - 1;
    var steps = ticks(Math.min.apply(null, all.map(function (e) { return e.down; })), Math.max.apply(null, all.map(function (e) { return e.up; }))), low = steps[0], span = steps[steps.length - 1] - low || 1;
    var at = function (v) { return pct((v - low) / span); };
    all.forEach(function (e, i) { if (!chart.items[i].none && (best < 0 || e.up > all[best].up)) best = i; });
    // Where there is no room for a figure on each, the highest keeps its own, and the newest where nothing beside it is in the way.
    var keeps = function (i) { return i === best || (i === last && last - best > 2 && (chart.items[i - 1].none || all[i - 1].up < all[i].up)); };
    // Under narrow bars only every second, fourth or twelfth name has room, counted from the newest. Which of them it is, the stylesheet
    // picks by the width of a bar; n1 to n12 say where a name is shown, and where its year stands under it.
    var named = function (i, k) { return (last - i) % k === 0; };
    var names = function (i) { return EVERY.map(function (k) { return named(i, k) ? " n" + k : ""; }).join(""); };
    var years = function (i) {
      return EVERY.map(function (k) { return named(i, k) && !(i >= k && chart.items[i - k].under === chart.items[i].under) ? " n" + k : ""; }).join("");
    };
    return '<div class="xbc xbc-cols"><div class="xbc-grid" aria-hidden="true">' + steps.map(function (v) { return '<i style="bottom:' + at(v) + '"' + (v ? "" : ' class="base"') + "><span>" + esc(chart.axis(v)) + "</span></i>"; }).join("") + "</div>" +
      group(chart, "xbc-slots", chart.items.map(function (it, i) {
        var base = { up: 0, down: 0 }, drawn = it.none ? [] : it.segs.filter(function (s) { return s.v; });
        var bars = drawn.map(function (s) {
          var up = s.v > 0, k = up ? "up" : "down", from = base[k], inner = up ? base.up + s.v < all[i].up : base.down + s.v > all[i].down;
          base[k] += s.v;
          return '<i class="xbc-bar ' + k + (inner ? " inner" : "") + (it.part ? " part" : "") + '" style="' + (up ? "bottom:" + at(from) : "top:" + pct(1 - (from - low) / span)) + ";height:" + pct(Math.abs(s.v) / span) + ";" + colour(s.c) + '"></i>';
        }).join("");
        return mark(chart, it, !i, "xbc-col", (it.cut ? '<i class="xbc-cut"></i>' : "") + '<span class="xbc-plot">' + (it.none ? '<i class="xbc-none" style="bottom:' + at(0) + '"></i>' : bars) +
          '<em class="xbc-cap' + (keeps(i) ? " keep" : "") + (i !== best && last - best < 10 ? " near" : "") + '" style="bottom:' + (it.none ? "calc(" + at(0) + " + 46px)" : at(all[i].up)) + '">' + esc(it.none || it.figure) + "</em></span>" + '<span class="xbc-short' + names(i) + '">' + esc(it.name) + "</span>" + (chart.items.some(function (x) { return x.under; }) ? '<span class="xbc-under' + years(i) + '">' + esc(it.under) + "</span>" : ""));
      }).join("")) + "</div>";
  }

  function legend(items) {
    return '<div class="xbc-legend">' + items.map(function (k) { return '<span><i class="xbc-key ' + (k.look ? esc(k.look) : "") + '"' + (k.c ? ' style="' + colour(k.c) + '"' : "") + "></i>" + esc(k.text) + "</span>"; }).join("") + "</div>";
  }

  // ---- Chart or table. Where the device keeps nothing, the choice holds until the page is closed.
  function kept() {
    if (!views) { try { views = JSON.parse(localStorage.getItem(KEEP)) || {}; } catch (e) { views = {}; } }
    return views;
  }
  function view(id) { return kept()[id] === "table" ? "table" : "chart"; }
  function setView(id, v) { kept()[id] = v; try { localStorage.setItem(KEEP, JSON.stringify(views)); } catch (e) { /* see kept() */ } }
  function away(id) { return view(id) === "chart" ? " xbc-away" : ""; }
  function viewSwitch(id) {
    var now = view(id);
    return '<div class="seg" role="group" aria-label="Show as">' + [["chart", "Chart"], ["table", "Table"]].map(function (v) { return '<button type="button" data-xbc-view="' + esc(id + "|" + v[0]) + '" aria-pressed="' + (v[0] === now) + '">' + v[1] + "</button>"; }).join("") + "</div>";
  }

  // ---- The tip. held: the mark it stands with, for a tap and the keyboard; the mouse carries it along.
  function hide() { held = null; if (tip) tip.hidden = true; }
  // Over the place, else under it, else beside the buttons: the first that is whole on the screen and leaves the Chart / Table buttons free.
  function height(doc, r, left, y) {
    var end = doc.defaultView.innerHeight - r.height - 4, fit = function (v) { return Math.max(4, Math.min(v, end)); };
    var busy = Array.prototype.map.call(doc.querySelectorAll("[data-xbc-view]"), function (b) { return b.getBoundingClientRect(); }).filter(function (b) { return b.width && left < b.right && left + r.width > b.left; });
    var free = function (v) { return !busy.some(function (b) { return v < b.bottom + 4 && v + r.height > b.top - 4; }); };
    var places = [y - r.height - 12, y + 24], ok = places.filter(function (v) { return v === fit(v) && free(v); });
    busy.forEach(function (b) { places.push(b.bottom + 6, b.top - r.height - 6); });
    return ok.length ? ok[0] : places.map(fit).concat(places[0]).filter(free).concat(fit(y + 24))[0];
  }
  function show(m, x, y) {
    var doc = m.ownerDocument, room = doc.documentElement.clientWidth;
    if (!tip) { tip = doc.createElement("div"); tip.className = "xbc-tip"; tip.setAttribute("aria-hidden", "true"); doc.body.appendChild(tip); }
    tip.innerHTML = m.querySelector(".xbc-said").innerHTML; tip.hidden = false;
    tip.style.left = tip.style.top = "0";
    var r = tip.getBoundingClientRect(), left = Math.max(6, Math.min(x - r.width / 2, room - r.width - 6));
    tip.style.left = left + "px";
    tip.style.top = height(doc, r, left, y) + "px";
  }
  function hold(m) {
    var r = m.getBoundingClientRect(), win = m.ownerDocument.defaultView;
    if (r.bottom < 0 || r.top > win.innerHeight) { hide(); return; }
    show(m, r.left + r.width / 2, r.top); held = m;
  }

  var roots = new WeakMap();
  function listen(root, id, on) {
    var charts = roots.get(root);
    if (charts) { charts[id] = on; return; }
    charts = {}; charts[id] = on; roots.set(root, charts);
    var win = root.ownerDocument.defaultView, by = "mouse";
    var markOf = function (e) { var m = e.target.closest ? e.target.closest(MARK) : null; return m && root.contains(m) ? m : null; };
    var marksOf = function (m) { return Array.prototype.slice.call(m.closest(CHART).querySelectorAll(MARK)); };
    // The same mark after the page has drawn again.
    var again = function (key) { return Array.prototype.filter.call(root.querySelectorAll(MARK), function (m) { return m.getAttribute("data-xbc-key") === key; })[0]; };
    root.addEventListener("pointermove", function (e) { var m = markOf(e); if (m && e.pointerType === "mouse") { held = null; show(m, e.clientX, e.clientY); } });
    root.addEventListener("pointerout", function (e) { var m = markOf(e); if (m && e.pointerType === "mouse" && !m.contains(e.relatedTarget)) hide(); });
    win.addEventListener("pointerdown", function (e) { by = e.pointerType; if (!markOf(e)) hide(); }, true);
    root.addEventListener("click", function (e) {
      var sw = e.target.closest("[data-xbc-view]"), m = markOf(e);
      if (sw) {
        var at = sw.getAttribute("data-xbc-view").lastIndexOf("|"), chart = sw.getAttribute("data-xbc-view").slice(0, at), v = sw.getAttribute("data-xbc-view").slice(at + 1);
        hide(); setView(chart, v); charts[chart].view(v);
      } else if (m) {
        var name = m.closest(CHART).getAttribute("data-xbc"), key = m.getAttribute("data-xbc-key"), keys = m.matches(":focus-visible");
        if (m.tagName === "BUTTON") charts[name].pick(key.slice(name.length + 1));
        m = again(key);
        if (!m) hide(); else if (by !== "mouse" || keys) hold(m);
      }
    });
    root.addEventListener("focusin", function (e) {
      var m = markOf(e);
      if (!m) return;
      marksOf(m).forEach(function (x) { x.setAttribute("tabindex", x === m ? "0" : "-1"); });
      if (m.matches(":focus-visible")) hold(m);
    });
    root.addEventListener("focusout", function (e) { if (markOf(e) && held) hide(); });
    root.addEventListener("keydown", function (e) {
      var m = markOf(e);
      if (e.key === "Escape") hide();
      if (!m || e.ctrlKey || e.altKey || e.metaKey) return;
      var all = marksOf(m), i = all.indexOf(m), to = { ArrowRight: i + 1, ArrowDown: i + 1, ArrowLeft: i - 1, ArrowUp: i - 1, Home: 0, End: all.length - 1 }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      if (all[to]) all[to].focus();
    });
    win.addEventListener("scroll", function () { if (held && held.isConnected) hold(held); else hide(); }, { passive: true, capture: true });
  }

  return { COLOURS: COLOURS, rows: rows, columns: columns, legend: legend, viewSwitch: viewSwitch, view: view, away: away, listen: listen, ticks: ticks, money: money };
});
