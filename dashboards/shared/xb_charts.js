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
 *              marks: [{ at, look }], look "pace" for the dotted one,
 *              from: for steps, where its one seg begins instead of at zero: a slice taken off what is left
 *     columns: figure (over the bar, where there is room), under: the year the bar belongs to, for every bar: it is written
 *              once, under the first name of that year that is shown, so a year never stands under a name of another one }
 *   c is a name out of COLOURS. A bar starts at zero; a loss goes to the left, or down. A small amount keeps 3px, a zero has no bar.
 * dots({ id, label, items, xName, yName, xAxis, yAxis, line: { y, text } })   a dot for each item: x across, y up. x is over zero and
 *                                           its scale goes in steps of ten times, so small and large ones both have room; line: a
 *                                           dashed line over the whole width.
 *   An item: { key, name, tip, open, x, y, c, loss: true (red, and value says so), value: its figure, written after its name }, or none: "No cost" instead of y: a dashed
 *     ring under the scale. A name stands where it is free, in a narrow, a middle and a wide drawing; one without room stands under the chart.
 * beside({ id, label, items, side, stack, panel(key) })   the ten best on the left, in view while the page scrolls, and what is picked on the right;
 *                                           in a narrow window nothing is open from the start, and the pressed line's part opens as a pop-up (xb_layer.js). The first line is open from the start in a wide one. stack: long names, the bar under them.
 *   An item: { key, name, note: a small line under the name, v, value, sub }. No tip: every figure stands there.
 *   panel(key) -> { title, about: [lines], html }, or with { best: { label, items, word: "products", detail(key) } }: the first FIRST of them as bars, the rest
 *     one press away; a press opens detail(key) in its place. An item of it can have extra: { value, sub, bad }: a second figure. foot: HTML under all of it.
 *   side = what the reader opened, one object for each list, kept by the page: {} to start with. A line that is no longer in the list gives way to the first.
 * part(lines, side, first)                  the lines of a long list that are on screen: the first ones, or as many as the reader asked for. The picked line stays under the first ones.
 * more(id, total, side, first, word)        the buttons for it: "Show all" (a long list opens STEP lines at a time) and "First 10 only". They stand in the heading, and beside()
 *                                           takes the same as more: it stands under the lines too. id and side as for beside().
 * fewer(id, total, open, first, word)       the same for a dots() chart, all at once: press() keeps it as side.dots.
 *   openLine(items, side)                   the key of the line that is open, "" for none.
 *   narrow()                                whether the window has no room for the two beside each other.
 *   sides(root, id, side(list), draw)       takes the presses of a beside() part, and of its Chart / Table buttons. An id can have the name of its list after a colon ("lines:brands"): side(list) gets it.
 *   bring(root, id)                         scrolls to the open line of it and gives it the focus.
 *   fold(id, side, key, text, html())       a part of the panel that a press opens and shuts.
 * split({ items: [{ name, short, v, c, text }], over })   one amount and where it goes: a bar in parts, each with its name (short: a shorter one) and text in it, or under the bar where one has no room. A part without c is not
 *                                           known: a dashed box. A loss (loss: true) is no part: only its words. over: { at, text }: the amount itself, marked when the parts are more.
 * sizes({ caption, cols, rows: [{ name, cells: [{ v, left } or null] }] })   a grid: v large, left small under it, red with its words when none is left. Its heading stands in the first column, in the line of the sizes.
 * legend([{ text, c, look }])               look: "part", "none", "line" or "pace"; without it a full box.
 * viewSwitch(id), view(id)                  the Chart / Table buttons, and which one is on. The choice stays on this device.
 * away(id)                                  the class for the .scroll box of the exact table, "" while the table shows. Behind the chart the
 *                                           table keeps its boxes, unseen and out of the reading order, so a page that reads the
 *                                           cells for a file finds the same rows either way.
 * listen(root, id, { pick(key), view(v) })  the tip, the keyboard and the presses, for everything that is ever drawn in root. The
 *                                           page draws again; a mark is found again by its data-xbc-key ("id|key").
 * ticks(low, high), money(cents)            round steps for a scale; "S$12.3k" for an axis.
 * The tip is the same for the mouse, a tap and the keyboard; it stays whole on the screen and off the Chart / Table buttons. A chart is one tab stop; the arrow keys go from mark to mark.
 * Tests: tests/test_xb_charts.py, tests/test_hub_beside.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBCharts = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var COLOURS = ["mg", "jbm", "shopify", "shopee", "lazada", "other", "rest", "old", "one", "soft", "cost", "fees", "spend", "left"];     // the names in xb_charts.css
  var KEEP = "xb-charts-view-v1", APART = 0.16, EVERY = [1, 2, 4, 12], STEPS = [1, 2, 2.5, 5, 10];
  var MARK = "[data-xbc-key]", CHART = "[data-xbc]", FIRST = 5, STEP = 200, NONE_LEFT = "none left", NARROW = "(max-width: 820px)", views = null, tip = null, held = null;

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
  function ends(item) { var e = { up: 0, down: 0 }, to; if (item.from !== undefined && !item.none) { to = number(item.from) + number(item.segs[0].v); return { up: Math.max(item.from, to, 0), down: Math.min(item.from, to, 0) }; } if (!item.none) item.segs.forEach(function (s) { if (number(s.v) > 0) e.up += s.v; else e.down += s.v; }); return e; }
  // A mark: a button when a press opens something, else a picture with a name. What the tip says stands in it, hidden. Without a tip
  // all of it stands on the page, and the name of the mark has it.
  function mark(chart, item, first, cls, inner, style) {
    var press = item.open !== undefined, tag = press ? "button" : "div", how = item.state ? item.state.text : item.none, extra = item.extra ? item.extra.value + " " + item.extra.sub : "", tip = item.tip || [item.note, item.value, item.sub, extra].filter(Boolean);
    var said = [item.name].concat(how && tip.indexOf(how) < 0 ? how : [], tip).join(". ");
    return "<" + tag + (press ? ' type="button" aria-expanded="' + !!item.open + '"' : ' role="img"') + ' class="xbc-m ' + cls + '" data-xbc-key="' + esc(chart.id + "|" + item.key) + '" tabindex="' + (first ? 0 : -1) + '"' + (style ? ' style="' + style + '"' : "") + ' aria-label="' + esc(said) + '">' +
      inner + (item.tip ? '<span class="xbc-said" hidden>' + item.tip.map(function (t, i) { return i ? "<span>" + esc(t) + "</span>" : "<b>" + esc(t) + "</b>"; }).join("") + "</span>" : "") + "</" + tag + ">";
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
    var slice = function (it) { var v = it.segs[0].v; return v ? '<i class="xbc-bar xbc-slice" style="left:' + at(Math.min(it.from, it.from + v)) + ";width:" + wide(v) + ";" + colour(it.segs[0].c) + '"></i>' : ""; };
    var labels = (chart.axis || []).filter(function (a) { var x = (a.at - low) / (high - low); return !taken.some(function (t) { return Math.abs(t - x) < APART; }) && taken.push(x); });
    return '<div class="xbc">' + (labels.length ? '<div class="xbc-axis" aria-hidden="true"><span>' + labels.map(function (a) { return '<i style="left:' + at(a.at) + '"' + (a.at === low ? ' class="first"' : "") + ">" + esc(a.text) + "</i>"; }).join("") + "</span></div>" : "") +
      group(chart, "xbc-rows", chart.items.map(function (it, i) {
        return mark(chart, it, !i, "xbc-row" + (it.total ? " total" : ""), '<span class="xbc-name">' + esc(it.name) + (it.state ? '<small><span class="pill ' + esc(it.state.level) + '">' + esc(it.state.text) + "</span></small>" : "") + "</span>" +
          '<span class="xbc-track"><i class="xbc-zero" style="left:' + at(0) + '"></i>' + (it.none ? '<i class="xbc-none" style="left:' + at(0) + '">' + esc(it.none) + "</i>" : it.from !== undefined ? slice(it) : side(it, true) + side(it, false)) +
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
        return mark(chart, it, !i, "xbc-col", '<span class="xbc-plot">' + (it.none ? '<i class="xbc-none" style="bottom:' + at(0) + '"></i>' : bars) +
          '<em class="xbc-cap' + (keeps(i) ? " keep" : "") + (i !== best && last - best < 10 ? " near" : "") + '" style="bottom:' + (it.none ? "calc(" + at(0) + " + 46px)" : at(all[i].up)) + '">' + esc(it.none || it.figure) + "</em></span>" + '<span class="xbc-short' + names(i) + '">' + esc(it.name) + "</span>" + (chart.items.some(function (x) { return x.under; }) ? '<span class="xbc-under' + years(i) + '">' + esc(it.under) + "</span>" : ""));
      }).join("")) + "</div>";
  }

  // ---- Dots. The heights are fixed, the widths are not: a name keeps its place in every width of its drawing (LOOKS), or it is not there.
  var FIELD = { high: 300, lane: 44, left: 46, right: 16 }, LETTER = 7.2, LINE = 18, DOT = 9, LOOKS = [["narrow", [270, 300, 330, 370, 420, 470, 519]], ["middle", [520, 560, 610, 660, 720, 779]], ["wide", [780, 860, 950, 1050, 1160, 1280, 1400]]];
  // The places of a name beside its dot: [class, left edge from the dot's middle, bottom edge from it], for a name w wide.
  function spots(w) { return [["r", 13, -9], ["l", -13 - w, -9], ["a", -w / 2, 11], ["b", -w / 2, -11 - LINE], ["ar", -6, 11], ["al", 6 - w, 11], ["br", -6, -11 - LINE], ["bl", 6 - w, -11 - LINE]]; }
  function touch(a, b) { return a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1]; }
  /* place(marks, line, widths) -> { names: the place of each mark's name or "", line }. marks: [{ x: 0 to 1, up: px, text }]. The largest go first. */
  function place(marks, line, widths) {
    var boxes = widths.map(function (w) { var inner = w - FIELD.left - FIELD.right; return { w: inner, taken: marks.map(function (m) { return [m.x * inner - DOT, m.up - DOT, m.x * inner + DOT, m.up + DOT]; }) }; });
    // The first option that is free in every width, or over.
    var fit = function (options, over, more) {
      for (var i = 0; i < options.length; i++) {
        var got = boxes.map(options[i].box);
        if (got.every(function (b, k) { return b[0] >= -2 && b[2] <= boxes[k].w + FIELD.right - 2 && b[1] >= -FIELD.lane && b[3] <= FIELD.high + LINE && !boxes[k].taken.concat(more || []).some(function (t) { return touch(b, t); }); })) {
          got.forEach(function (b, k) { boxes[k].taken.push(b); });
          return options[i].key;
        }
      }
      return over;
    };
    // A name keeps off the dashed line if it can, else it stands over it: the name has the page's colour behind it.
    var names = marks.map(function () { return ""; }), off = line ? [[0, line.up - 1, 9999, line.up + 1]] : [];
    marks.map(function (m, i) { return i; }).sort(function (a, b) { return marks[b].x - marks[a].x; }).forEach(function (i) {
      var m = marks[i];
      var free = spots(m.text.length * LETTER).map(function (p) { return { key: p[0], box: function (b) { var x = m.x * b.w + p[1], y = m.up + p[2]; return [x, y, x + m.text.length * LETTER, y + LINE]; } }; });
      names[i] = fit(free, "", off) || fit(free, "");
    });
    // The line's own name comes last: the words over the chart say what it is as well.
    var at = "";
    if (line) {
      var w = line.text.length * LETTER;
      at = fit([["ra", 1, 3], ["rb", 1, -3 - LINE], ["la", 0, 3], ["lb", 0, -3 - LINE]].map(function (p) { return { key: p[0], box: function (b) { var x = p[1] ? b.w - w : 0; return [x, line.up + p[2], x + w, line.up + p[2] + LINE]; } }; }), "");
    }
    return { names: names, line: at };
  }
  function dots(chart) {
    var ten = function (v) { if (!(number(v) > 0)) throw new Error("a dot needs an amount over zero"); return Math.log10(v); }, xs = chart.items.map(function (it) { return ten(it.x); }), first = Math.floor(Math.min.apply(null, xs) + 1e-9), last = Math.max(first + 1, Math.ceil(Math.max.apply(null, xs) - 1e-9));
    var known = chart.items.filter(function (it) { return !it.none; }).map(function (it) { return number(it.y); }).concat(chart.line ? number(chart.line.y) : []), steps = known.length ? ticks(Math.min.apply(null, known.concat(0)), Math.max.apply(null, known.concat(0))) : [0], low = steps[0], span = steps[steps.length - 1] - low || 1;
    var up = function (v) { return (v - low) / span * FIELD.high; }, across = function (v) { return (v - first) / (last - first); }, lane = chart.items.some(function (it) { return it.none; }), px = function (v) { return +v.toFixed(1) + "px"; };
    var marks = chart.items.map(function (it, i) { return { x: across(xs[i]), up: it.none ? -FIELD.lane / 2 : up(it.y), text: it.name + " " + (it.none || it.value) }; }), line = chart.line ? { up: up(chart.line.y), text: chart.line.text } : null;
    var looks = LOOKS.map(function (l) { return { cls: l[0], at: place(marks, line, l[1]) }; }), xTicks = [];
    for (var k = first; k <= last; k++) xTicks.push(k);
    return '<div class="xbc xbc-dots"><p class="xbc-axisname">' + esc(chart.yName) + '</p><div class="xbc-field' + (lane ? " lane" : "") + '" style="--high:' + FIELD.high + "px;--lane:" + (lane ? FIELD.lane : 0) + "px;--left:" + FIELD.left + "px;--right:" + FIELD.right + 'px"><div class="xbc-back" aria-hidden="true">' +
      steps.map(function (v) { return '<i class="xbc-level' + (v ? "" : " base") + '" style="bottom:' + px(up(v)) + '"><span>' + esc(chart.yAxis(v)) + "</span></i>"; }).join("") + (lane ? '<i class="xbc-level bare" style="bottom:' + px(-FIELD.lane / 2) + '"><span>None</span></i>' : "") +
      xTicks.map(function (v, i) { return '<i class="xbc-x' + (i ? i === xTicks.length - 1 ? " last" : "" : " first") + '" style="left:' + pct(across(v)) + '">' + esc(chart.xAxis(Math.pow(10, v))) + "</i>"; }).join("") +
      (line ? '<i class="xbc-line" style="bottom:' + px(line.up) + '"></i>' + looks.map(function (l) { return l.at.line ? '<span class="xbc-linename ' + l.cls + " " + l.at.line + '" style="bottom:' + px(line.up) + '">' + esc(line.text) + "</span>" : ""; }).join("") : "") + "</div>" +
      group(chart, "xbc-spots", chart.items.map(function (it, i) {
        return mark(chart, it, !i, "xbc-dot", '<i class="xbc-point' + (it.none ? " none" : it.loss ? " loss" : "") + '"' + (it.none ? "" : ' style="' + colour(it.c) + '"') + "></i>" +
          looks.map(function (l) { return l.at.names[i] ? '<span class="xbc-tag ' + l.cls + " " + l.at.names[i] + '">' + esc(marks[i].text) + "</span>" : ""; }).join(""), "left:" + pct(marks[i].x) + ";bottom:" + px(marks[i].up));
      }).join("")) + '</div><p class="xbc-axisname end">' + esc(chart.xName) + "</p>" + looks.map(function (l) {
        var out = marks.filter(function (m, i) { return !l.at.names[i]; }).map(function (m) { return m.text; }).concat(line && !l.at.line ? line.text : []);
        return out.length ? '<p class="xbc-noroom ' + l.cls + '">No room for ' + (out.length === 1 ? "this name" : "these names") + ": " + esc(out.join(", ")) + ".</p>" : "";
      }).join("") + "</div>";
  }

  // ---- Side by side. The open part stands in the page right after its line, once: beside it by the stylesheet, under it on a phone.
  function press(side, what, key, open) {
    if (what === "line") { side.line = open ? "" : key; side.over = narrow() && !open; side.inner = ""; side.all = false; side.more = {}; }
    else if (what === "inner") { side.inner = open ? "" : key; }
    else if (what === "all") side.all = !side.all;
    else if (what === "more") side.shown = (side.shown || 0) + STEP;
    else if (what === "first") { side.shown = 0; side.extra = side.line; }
    else if (what === "dots") side.dots = !side.dots;
    else { side.more = side.more || {}; side.more[what] = !side.more[what]; }
  }
  function innerId(id) { return id.replace(/:|$/, "Best$&"); }
  function doing(id, what, text, more) { return '<button type="button" class="xbc-link" data-xbc-do="' + esc(id + "|" + what) + '"' + (more || "") + ">" + esc(text) + "</button>"; }
  function part(items, side, first) {
    var n = Math.max(first, side.shown || 0);
    return items.filter(function (it, i) { return i < n || (it.key === side.line && it.key === side.extra); });
  }
  function more(id, total, side, first, word) {
    if (total <= first) return "";
    var n = Math.min(total, Math.max(first, side.shown || 0)), left = total - (side.shown || 0), all = "Show all " + total.toLocaleString("en-SG") + " " + word;
    return (n < total ? doing(id, "more", left <= STEP ? all : side.shown ? "Show " + STEP + " more" : "Show " + STEP + " of " + total.toLocaleString("en-SG") + " " + word) : "") + (n > first ? doing(id, "first", "First " + first + " only") : "");
  }
  function fewer(id, total, open, first, word) { return total > first ? doing(id, "dots", open ? "First " + first + " only" : "Show all " + total + " " + word) : ""; }
  // One line: its name, its bar and its figures. most: the amount of the longest bar. A line without an amount over zero has no bar.
  function line(it, most, c) {
    var two = function (cls, big, small) { return '<span class="' + cls + '">' + esc(big) + (small ? "<small>" + esc(small) + "</small>" : "") + "</span>"; };
    return '<span class="xbc-name"><span>' + esc(it.name) + "</span>" + (it.note ? "<small>" + esc(it.note) + "</small>" : "") + "</span>" + (it.extra ? two("xbc-val xbc-extra" + (it.extra.bad ? " bad" : ""), it.extra.value, it.extra.sub) : "") +
      '<span class="xbc-track">' + (number(it.v) > 0 ? '<i class="xbc-bar" style="width:' + pct(it.v / most) + ";" + colour(c) + '"></i>' : "") + "</span>" + two("xbc-val", it.value, it.sub);
  }
  function narrow() { return typeof matchMedia === "function" && matchMedia(NARROW).matches; }
  // A pop-up opens only for a line that was pressed as one, not for the one that stood open beside the list.
  function openLine(items, side) {
    var there = items.some(function (it) { return it.key === side.line; });
    return narrow() ? (there && side.over ? side.line : "") : there ? side.line : items[0].key;
  }
  function beside(chart) {
    var open = openLine(chart.items, chart.side), most = Math.max.apply(null, chart.items.map(function (it) { return it.v; }));
    return '<div class="xbc xbc-beside' + (chart.stack ? " stack" : "") + (chart.more && chart.side.shown ? " long" : "") + '" style="--of:' + chart.items.length + ";--all:" + (chart.items.length + (chart.more ? 1 : 0)) + '">' + group(chart, "xbc-rows", chart.items.map(function (it, i) {
      var on = it.key === open;
      return mark(chart, Object.assign({}, it, { open: on }), on || (!open && !i), "xbc-row", line(it, most, "one"), "--n:" + i) + (on ? sideOf(chart, chart.panel(it.key)) : "");
    }).join("") + (chart.more ? '<div class="xbc-moreof" style="--n:' + chart.items.length + '">' + chart.more + "</div>" : "")) + "</div>";
  }
  function sideOf(chart, p) {
    var best = p.best, many = best && best.items.length > FIRST, all = many && !!chart.side.all;
    return '<div class="xbc-panel" role="region" aria-label="' + esc(p.title) + '"><div class="xbc-panel-head"><div><h3>' + esc(p.title) + "</h3>" + p.about.filter(Boolean).map(function (t) { return "<p>" + esc(t) + "</p>"; }).join("") + "</div>" + (p.big ? '<div class="xbc-big"><b>' + esc(p.big.value) + "</b>" + (p.big.sub ? '<span class="' + (p.big.bad ? "bad" : "") + '">' + esc(p.big.sub) + "</span>" : "") + "</div>" : "") +
      (many ? doing(chart.id, "all", all ? "First " + FIRST + " only" : "Show all " + best.items.length, ' aria-expanded="' + all + '"') : "") + "</div>" + (best ? bestOf(chart, best, all) : detailOf(p.html)) +
      (many && !all ? doing(chart.id, "all", "Show all " + best.items.length + " " + best.word) : "") + (p.foot ? '<div class="xbc-folds">' + p.foot + "</div>" : "") + "</div>";
  }
  function detailOf(html) { return '<div class="xbc-detail">' + html + "</div>"; }
  function bestOf(chart, best, all) {
    var list = all ? best.items : best.items.slice(0, FIRST), most = Math.max.apply(null, best.items.map(function (it) { return it.v; })), open = chart.side.inner, some = list.some(function (it) { return it.key === open; });
    return group({ id: innerId(chart.id), label: best.label }, "xbc-best", list.map(function (it, i) {
      var on = it.key === open;
      return mark({ id: innerId(chart.id) }, Object.assign({}, it, { open: on }), on || (!some && !i), "xbc-row", '<i class="xbc-turn"></i>' + line(it, most, "soft")) + (on ? detailOf(best.detail(it.key)) : "");
    }).join(""));
  }
  function fold(id, side, key, text, html) {
    var on = !!(side.more && side.more[key]);
    return '<div class="xbc-fold">' + doing(id, key, text, ' aria-expanded="' + on + '"') + (on ? '<div class="xbc-more">' + html() + "</div>" : "") + "</div>";
  }
  /* The width in px that a part needs for its name over its figure, with the letters and the padding of xb_charts.css. Rather too
   * wide than cut. The stylesheet holds it against the part's own width, so each part decides for itself, at every width of the bar. */
  function need(it) {
    var wide = function (text) { return String(text).split("").reduce(function (n, c) { return n + (/[ilj.,' ]/.test(c) ? .28 : /[frt]/.test(c) ? .4 : /[mwMW]/.test(c) ? .93 : /[A-Z]/.test(c) ? .68 : .59); }, 0); };
    return Math.ceil(Math.max(wide(shortOf(it)) * 12.5, wide(it.text) * 15.2) * 1.03 + 14);
  }
  function shortOf(it) { return it.short || it.name; }
  function split(p) {
    var sum = p.items.reduce(function (n, it) { return n + Math.max(0, number(it.v)); }, 0), most = Math.max(sum, p.over ? number(p.over.at) : 0);
    var bars = p.items.filter(function (it) { return it.v > 0; });
    // The name stands in its part where that has room for it, else under the bar. A part without a bar is always there.
    var room = function (it) { return "--s:" + (it.v / most).toFixed(4) + ";--need:" + need(it) + "px"; }, under = function (it) { return sum && it.v > 0 ? ' class="xbc-out"' : ""; };
    return '<div class="xbc-split">' + (sum ? '<div class="xbc-parts" aria-hidden="true">' + bars.map(function (it) { return '<i class="' + (it.c ? "xbc-bar" + (it.c === "cost" ? " ink" : "") : "xbc-none") + '" style="width:' + pct(it.v / most) + ";" + room(it) + (it.c ? ";" + colour(it.c) : "") + '"><span>' + esc(shortOf(it)) + "<b>" + esc(it.text) + "</b></span></i>"; }).join("") +
      (p.over ? '<i class="xbc-mark" style="left:' + pct(p.over.at / most) + '"></i>' : "") + "</div>" : "") + '<div class="xbc-legend">' + p.items.map(function (it) { return it.loss ? '<span class="bad">' + esc(it.name) + " <b>" + esc(it.text) + "</b></span>" : "<span" + under(it) + (under(it) ? ' style="' + room(it) + '"' : "") + '><i class="xbc-key ' + (it.c ? "" : "none") + '"' + (it.c ? ' style="' + colour(it.c) + '"' : "") + "></i>" + esc(it.name) + " <b>" + esc(it.text) + "</b></span>"; }).join("") +
      (p.over ? '<span><i class="xbc-key line"></i>' + esc(p.over.text) + "</span>" : "") + "</div></div>";
  }
  function sizes(t) {
    return '<div class="xbc-sizes"><table data-dressed data-noexport><thead><tr><th data-nosort>' + esc(t.caption) + '<span class="sr">, by colour</span></th>' + t.cols.map(function (c) { return "<th data-nosort>" + esc(c) + "</th>"; }).join("") + "</tr></thead><tbody>" + t.rows.map(function (r) {
      return '<tr><th scope="row">' + esc(r.name) + "</th>" + r.cells.map(function (c) { return !c ? "<td></td>" : '<td class="' + (c.left !== null && c.left <= 0 ? "out" : "") + '"><b>' + esc(c.v) + "</b><small>" + (c.left === null ? "no stock figure" : c.left <= 0 ? NONE_LEFT : esc(c.left) + " left") + "</small></td>"; }).join("") + "</tr>";
    }).join("") + "</tbody></table></div>";
  }
  function sides(root, id, side, draw) {
    var take = function (what) { return function (key, list, open) { press(side(list), what, key, open); draw(); }; };
    listen(root, id, { pick: take("line"), view: draw, act: function (what, list) { press(side(list), what); draw(); } });
    listen(root, innerId(id), { pick: take("inner") });
    // Beside the list or over the page: drawn again when the window gets the other width.
    if (typeof matchMedia === "function") matchMedia(NARROW).addEventListener("change", function () { if (root.querySelector('[data-xbc="' + id + '"], [data-xbc^="' + id + ':"]')) draw(); });
  }
  // The open line under what stands at the top of the window (its scroll-margin): with its part beside it the whole list, else the line itself.
  function toTop(m) { (sideBy(m) && !m.closest(".xbc-beside.long") ? m.closest(".xbc-beside") : m).scrollIntoView({ block: "start", behavior: "instant" }); }
  function sideBy(m) { var p = m.nextElementSibling; return !!p && p.matches(".xbc-panel") && p.getBoundingClientRect().left >= m.getBoundingClientRect().right - 1; }
  function bring(root, id) {
    var m = Array.prototype.filter.call(root.querySelectorAll(CHART), function (c) { return c.getAttribute("data-xbc") === id; }).map(function (c) { return c.querySelector(":scope > [aria-expanded=true]"); })[0];
    if (m) { m.focus({ preventScroll: true }); toTop(m); }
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
    if (!tip) { tip = doc.createElement("div"); tip.className = "xbc-tip"; tip.setAttribute("aria-hidden", "true"); }
    (m.closest("dialog") || doc.body).appendChild(tip);          // over a pop-up only what stands in it can be seen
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
    var has = function (m) { return !!m.querySelector(".xbc-said"); };                                     // a tip
    // Not the marks of a chart that stands inside this one.
    var marksOf = function (m) { var c = m.closest(CHART); return Array.prototype.filter.call(c.querySelectorAll(MARK), function (x) { return x.closest(CHART) === c; }); };
    var on = function (name) { return charts[name.split(":")[0]]; }, listOf = function (name) { return name.split(":").slice(1).join(":"); };
    // The same mark after the page has drawn again.
    var again = function (key) { return Array.prototype.filter.call(root.querySelectorAll(MARK), function (m) { return m.getAttribute("data-xbc-key") === key; })[0]; };
    root.addEventListener("pointermove", function (e) { var m = markOf(e); if (m && has(m) && e.pointerType === "mouse") { held = null; show(m, e.clientX, e.clientY); } });
    root.addEventListener("pointerout", function (e) { var m = markOf(e); if (m && e.pointerType === "mouse" && !m.contains(e.relatedTarget)) hide(); });
    win.addEventListener("pointerdown", function (e) { by = e.pointerType; if (!markOf(e)) hide(); }, true);
    root.addEventListener("click", function (e) {
      var sw = e.target.closest("[data-xbc-view]"), go = e.target.closest("[data-xbc-do]"), m = markOf(e);
      if (go) {
        var said = go.getAttribute("data-xbc-do"), end = said.lastIndexOf("|"), of = said.slice(0, end), same = function () { return root.querySelectorAll('[data-xbc-do="' + CSS.escape(said) + '"]'); }, at0 = Array.prototype.indexOf.call(same(), go);
        // Under a list: the last line stays where it is and the first of the new ones is next; "First 10 only" goes to the start of them.
        var linesOf = function () { return Array.prototype.filter.call(root.querySelectorAll(CHART), function (c) { return c.getAttribute("data-xbc") === of; })[0].querySelectorAll(":scope > " + MARK); };
        var under = go.closest(".xbc-moreof"), n = under && linesOf().length, y = under && linesOf()[n - 1].getBoundingClientRect().top;
        on(of).act(said.slice(end + 1), listOf(of));
        if (under) {
          var now = linesOf(), less = now.length < n;
          (now[less ? 0 : n] || now[n - 1]).focus({ preventScroll: true });
          if (less) now[0].closest(".xbc-beside").scrollIntoView({ block: "start", behavior: "instant" }); else win.scrollBy(0, now[n - 1].getBoundingClientRect().top - y);
          return;
        }
        // "Show all" under the list is gone once all are there: the first of the new ones is next.
        if (!same()[at0]) { var fresh = same()[0] && same()[0].closest(".xbc-panel").querySelectorAll(".xbc-best > .xbc-m")[FIRST]; if (fresh) fresh.focus({ preventScroll: true }); }
      } else if (sw) {
        var at = sw.getAttribute("data-xbc-view").lastIndexOf("|"), chart = sw.getAttribute("data-xbc-view").slice(0, at), v = sw.getAttribute("data-xbc-view").slice(at + 1);
        hide(); setView(chart, v); on(chart).view(v);
      } else if (m) {
        var name = m.closest(CHART).getAttribute("data-xbc"), key = m.getAttribute("data-xbc-key"), keys = m.matches(":focus-visible"), open = m.getAttribute("aria-expanded") === "true";
        if (open && sideBy(m)) return;                           // it stands beside its line: there is always one open
        if (m.tagName === "BUTTON") on(name).pick(key.slice(name.length + 1), listOf(name), open);
        m = again(key);
        if (!m) hide(); else if (has(m) && (by !== "mouse" || keys)) hold(m);
        // Pressed from far down a long part: the new one is read from its start. The lines stay where they are on the screen.
        if (m && sideBy(m) && m.closest(".xbc-beside").getBoundingClientRect().top < m.parentNode.firstElementChild.getBoundingClientRect().top - 1) toTop(m);
      }
    });
    root.addEventListener("focusin", function (e) {
      var m = markOf(e);
      if (!m) return;
      marksOf(m).forEach(function (x) { x.setAttribute("tabindex", x === m ? "0" : "-1"); });
      if (has(m) && m.matches(":focus-visible")) hold(m);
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

  return { COLOURS: COLOURS, rows: rows, columns: columns, dots: dots, beside: beside, part: part, more: more, fewer: fewer, openLine: openLine, narrow: narrow, sides: sides, bring: bring, fold: fold, split: split, sizes: sizes, legend: legend, viewSwitch: viewSwitch, view: view, away: away, listen: listen, ticks: ticks, money: money };
});
