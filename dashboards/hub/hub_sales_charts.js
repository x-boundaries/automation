/* XB Performance Hub: past sales by month as charts, with one period for all of them (#292 rows 231 and 214).
 *
 * Charts: html(id) for "home" and "summary" (net sales by channel), "trend" (net sales, and the margin in a chart of its own),
 *   "market" (Shopee and Lazada as on their month cards), "stores" (one store at a time, as the store table has them) and "history"
 *   (MG and JBM in both books). Each has its tiles, its channel buttons, the exact table behind the Chart / Table switch
 *   (../shared/xb_charts.js) and its notes. Every figure comes from hub_metrics.js or the store and feed rows, as in the tables of the pages.
 * Period: period(span, storage) is the only owner of the months shown; every chart, tile and table asks it. The last 3, 6 or 12
 *   months, all, or a first and last month of one's own. It stays on this device. One that no longer fits the data gives LAST.
 * Two books: the months the Hub's model holds have every channel. Older ones come from the old book (parseAc1Money): the MG and JBM shops
 *   together, nothing else. They have their own colour, column and total, and are never added to nor compared with the other months.
 *   A month without a figure says so with its reason, and every total says how many months it holds.
 * make(env) -> { html(id), mount(root), refresh(), period }. env: { HM, XC, esc, how(notes), money(cents), arrow(change), dates(text), hold(draw), storage(),
 *   data() -> { model, feed (parseMarginFeed), market (the feed's own shape), stores (the store tables of
 *   hub_figures.js, which agree with the model), old (parseAc1Money or null), oldState: "in" | "loading" |
 *   "failed", oldNote }, channels(), platform(), month(), compare(), notes(id, months, channels), more() -> { button, cls } }.
 * Tests: tests/test_hub_sales_charts.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubSalesCharts = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var LAST = "6", CHOICES = [["3", "3M", "Last 3 months"], ["6", "6M", "Last 6 months"], ["12", "12M", "Last 12 months"], ["all", "All", "Every month"]];
  var KEEP = "xb-hub-sales-period-v1", SHORT = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" "), YM = /^\d{4}-(0[1-9]|1[0-2])$/;
  var IDS = ["home", "summary", "trend", "market", "stores", "history"], OWN = { mg: 1, jbm: 1, shopify: 1, esales: 1 }, TWO = [["shopee", "Shopee"], ["lazada", "Lazada"]];
  var OLD_NAME = "Shops only, old book", NOT_ZERO = "This is not zero.";

  function at(ym) { return +ym.slice(0, 4) * 12 + +ym.slice(5) - 1; }
  function ymOf(i) { return Math.floor(i / 12) + "-" + String(i % 12 + 1).padStart(2, "0"); }
  function add(ym, n) { return ymOf(at(ym) + n); }
  function list(from, to) { var out = []; for (var i = at(from); i <= at(to); i++) out.push(ymOf(i)); return out; }
  function short(ym) { return SHORT[+ym.slice(5) - 1] + " " + ym.slice(2, 4); }
  function words(p) { return p.from === p.to ? short(p.from) : short(p.from) + " - " + short(p.to); }
  function count(n) { return n === 1 ? "1 month" : n + " months"; }
  function sum(rows, f) { return rows.reduce(function (n, r) { return n + f(r); }, 0); }

  /* span() -> { first, last, sure }: the months there are. sure is false while the old book is not in: then a kept period that begins
   * before the first month known stays as it is, and its months say why they have no figure. */
  function period(span, storage) {
    var kept = null;
    function read() {
      var v = null;
      try { v = JSON.parse(storage().getItem(KEEP)); } catch (e) { /* nothing kept, or no place to keep it */ }
      return v && (v.last || YM.test(v.from) && YM.test(v.to)) ? v : { last: LAST };
    }
    function get() {
      var s = span(), c = kept = kept || read(), own = !c.last && c.from <= c.to && c.to <= s.last && (!s.sure || c.from >= s.first);
      if (own) return { from: c.from, to: c.to, last: "" };
      var k = CHOICES.some(function (x) { return x[0] === c.last; }) ? c.last : LAST, from = k === "all" ? s.first : add(s.last, 1 - k);
      return { from: s.sure && from < s.first ? s.first : from, to: s.last, last: k };
    }
    function set(v) { kept = v; try { storage().setItem(KEEP, JSON.stringify(v)); } catch (e) { /* kept until the page is closed */ } }
    return { get: get, last: function (k) { set({ last: k }); }, own: function (from, to) { set({ from: from, to: to }); } };
  }

  function make(env) {
    var HM = env.HM, XC = env.XC, esc = env.esc, only = {}, open = {}, root = null;
    var per = period(function () {
      var d = env.data(), ms = d.model.months, first = ms[0], last = ms[ms.length - 1];
      return { first: d.old && d.old.firstMonth < first ? d.old.firstMonth : first, last: d.old && d.old.lastMonth > last ? d.old.lastMonth : last, sure: d.oldState === "in" };
    }, env.storage);
    var sales = function (id) { return id === "home" || id === "summary" || id === "trend" || id === "history"; };

    // ---- What a chart can show: its parts in the order they stand on each other. chip: the button that shows a part alone.
    function parts(id, d) {
      if (id === "stores") return ((d.stores && d.stores.views) || []).map(function (v) {
        var g = d.model.groups.filter(function (x) { return x.channels.length === 1 && x.channels[0] === v.name && OWN[x.key]; })[0];
        return { key: v.name, chip: v.name, name: v.label, colour: !g ? "other" : g.key === "esales" ? "shopee" : g.key };
      });
      if (id === "market") return TWO.filter(function (p) { return env.platform() === "all" || env.platform() === p[1]; }).map(function (p) { return { key: p[0], chip: p[0], name: p[1], colour: p[0] }; });
      var picked = HM.selection(id === "home" ? [] : id === "history" ? ["mg", "jbm"] : env.channels(), HM.groupOptions(d.model)).values, name = function (k) { return HM.groupLabel(d.model, k); }, out = [];
      ["mg", "jbm", "shopify"].forEach(function (k) { if (picked.indexOf(k) >= 0) out.push({ key: k, chip: k, name: name(k), colour: k, groups: [k] }); });
      if (picked.indexOf("esales") >= 0) {
        if (splits(d)) TWO.forEach(function (p) { out.push({ key: p[0], chip: id === "trend" ? "esales" : p[0], name: p[1], colour: p[0], groups: ["esales"], platform: p[1] }); });
        else out.push({ key: "esales", chip: "esales", name: "Shopee + Lazada", colour: "shopee", groups: ["esales"] });
      }
      var rest = picked.filter(function (k) { return !OWN[k]; }), all = HM.groupOptions(d.model).filter(function (k) { return !OWN[k]; });
      if (rest.length) out.push({ key: "other", chip: "other", name: rest.length > 1 && rest.length === all.length ? "Wholesale and other" : rest.map(name).join(", "), colour: "other", groups: rest });
      return out;
    }
    // Shopee and Lazada stand apart only while the feed's two add up to the figure of both, in every month there is.
    function splits(d) { return !!d.feed && d.model.months.every(function (ym) { var two = platforms(d, ym), p = HM.monthPeriod(d.model, ym); return two && two.Shopee + two.Lazada === HM.totals(d.model, p.from, p.to, ["esales"]).sales; }); }
    function platforms(d, ym) {
      var m = d.feed.months.filter(function (x) { return x.month === ym; })[0];
      if (!m) return { Shopee: 0, Lazada: 0 };             // the feed has a month once it has a sale: splits() holds this against the model
      return m.platforms.Shopee && m.platforms.Lazada ? { Shopee: m.platforms.Shopee.sales, Lazada: m.platforms.Lazada.sales } : null;
    }

    // ---- One month: { month, label, kind: "new" | "old" | "none", why, partial, values: { part: cents }, total }
    function runs(d, ym) { return d.model.months.indexOf(ym) < 0 ? null : HM.monthPeriod(d.model, ym); }
    function dayLabel(p, ym) {
      var a = +HM.dayIso(p.from).slice(8), b = +HM.dayIso(p.to).slice(8);
      return p.partial || p.startsLate ? (a === b ? a : a + " to " + b) + " " + HM.monthLabel(ym) : HM.monthLabel(ym);
    }
    function dollars(v) { return Math.round(v * 100); }
    function month(id, d, ym, shown) {
      var p = runs(d, ym), i = d.old ? d.old.months.indexOf(ym) : -1, r = { month: ym, label: p ? dayLabel(p, ym) : HM.monthLabel(ym), kind: "none", why: "", partial: !!p && p.partial, late: !!p && p.startsLate, values: {}, total: null };
      var put = function (f) { r.kind = "new"; shown.forEach(function (x) { r.values[x.key] = f(x); }); r.total = sum(shown, function (x) { return r.values[x.key]; }); return r; };
      var none = function (why) { r.why = why; return r; };
      if (id === "stores") {
        var s = ((d.stores && d.stores.months) || []).filter(function (x) { return x.month === ym; })[0];
        r.own = s && shown.map(function (x) { return (s.views[x.key] || {}).own; }).filter(Boolean).join(", ") || "";      // whose figure it is, when hub_figures.js says so
        return s && shown.every(function (x) { return s.views[x.key]; }) ? put(function (x) { return dollars(s.views[x.key].sales); }) : none("The store table does not have this month.");
      }
      if (id === "market") {
        var m = d.market.months.filter(function (x) { return x.month === ym; })[0];
        if (m && shown.every(function (x) { return m.platforms[x.name]; })) return put(function (x) { return dollars(m.platforms[x.name].sales); });
        return none(p ? "There are no " + shown.map(function (x) { return x.name; }).join(" or ") + " sales in this month yet." : ym < d.model.months[0] ? before(d, shown) : "The Hub does not have this month.");
      }
      // History keeps the rule of its own table: a month of the old book is the old book's.
      if (p && !(id === "history" && i >= 0)) return put(function (x) { return x.platform ? platforms(d, ym)[x.platform] : HM.totals(d.model, p.from, p.to, x.groups).sales; });
      if (i >= 0 && inOld(shown) === "yes") { r.kind = "old"; r.label = HM.monthLabel(ym); r.partial = d.old.partial.indexOf(ym) >= 0; r.late = false; r.total = d.old.monthSales[i]; return r; }
      // The channel first: what has become of the old book is no reason for one that was never in it.
      if (ym < d.model.months[0] && inOld(shown) === "no") return none(before(d, shown));
      if (d.old && d.old.gaps.indexOf(ym) >= 0) return none("The old book has no report for this month.");
      if (inOld(shown) === "together" && (i >= 0 || ym < d.model.months[0] && !d.old)) return none("The old book has the MG and JBM shops together only.");
      if (ym < d.model.months[0] && d.oldState === "loading") return none("The old book is still loading.");
      if (ym < d.model.months[0] && d.oldState === "failed") return none("The old book could not be loaded.");
      return none("The Hub does not have this month.");
    }
    // Whether the old book has a figure for these parts: "yes" with both shops among them, "together" with one of the two, else "no".
    function inOld(shown) { var n = shown.filter(function (x) { return x.key === "mg" || x.key === "jbm"; }).length; return n === 2 ? "yes" : n ? "together" : "no"; }
    // The last month the old book has in a chart: on History all of its own, elsewhere those before the Hub's first month.
    function oldEnd(id, d) { return d.old ? d.old.months.filter(function (ym) { return id === "history" || ym < d.model.months[0]; }).pop() || "" : ""; }
    // The old book has neither online nor wholesale sales.
    function before(d, shown) {
      var other = shown.some(function (x) { return x.key === "other"; }), online = shown.some(function (x) { return x.key !== "mg" && x.key !== "jbm" && x.key !== "other"; });
      return (online ? other ? "Online and wholesale" : "Online" : "Wholesale") + " sales before " + HM.monthLabel(d.model.months[0]) + " are not in the Hub.";
    }

    // ---- One chart with its period: what every piece below draws from.
    function look(id) {
      var d = env.data(), all = parts(id, d), solo = id === "stores", chips = [];
      all.forEach(function (x) { if (chips.indexOf(x.chip) < 0) chips.push(x.chip); });
      if (chips.indexOf(only[id]) < 0) only[id] = "";
      var pick = only[id] || (solo ? chips[0] : ""), shown = all.filter(function (x) { return !pick || x.chip === pick; }), p = per.get();
      var name = pick ? chipName(all, pick) : id === "market" ? shown.map(function (x) { return x.name; }).join(" and ") : id === "history" ? "MG and JBM" : id === "home" || HM.selection(env.channels(), HM.groupOptions(d.model)).all ? "All channels" : shown.map(function (x) { return x.name; }).join(", ");
      var v = { id: id, d: d, all: all, chips: chips, pick: pick, solo: solo, shown: shown, name: name, p: p, rows: list(p.from, p.to).map(function (ym) { return month(id, d, ym, shown); }) };
      v.now = v.rows.filter(function (r) { return r.kind === "new"; }); v.old = v.rows.filter(function (r) { return r.kind === "old"; });
      v.groups = []; shown.forEach(function (x) { (x.groups || []).forEach(function (g) { if (v.groups.indexOf(g) < 0) v.groups.push(g); }); });
      return v;
    }
    function chipName(all, chip) { return all.filter(function (x) { return x.chip === chip; }).map(function (x) { return x.name; }).join(" + "); }
    function ofMonths(v, n) { return n + " of " + count(v.rows.length); }
    function tiles(v, ym) { return HM.homeTiles(v.d.model, v.d.feed, { month: ym, channels: v.groups }); }

    // ---- The period control
    // Where the two handles stand on the line of n steps, and the middle between them: each one takes the presses of its own side.
    function stand(a, b, n) { return "--a:" + a / (n || 1) * 100 + "%;--b:" + b / (n || 1) * 100 + "%;--m:" + (a + b) / 2 / (n || 1); }
    function lastMonths(p) { return '<div class="seg" role="group" aria-label="Last months">' + CHOICES.map(function (c) { return '<button type="button" data-sc-last="' + c[0] + '" title="' + c[2] + '" aria-pressed="' + (p.last === c[0]) + '">' + c[1] + "</button>"; }).join("") + "</div>"; }
    function control(p) {
      var d = env.data(), all = list(d.old && d.oldState === "in" && d.old.firstMonth < d.model.months[0] ? d.old.firstMonth : p.from < d.model.months[0] ? p.from : d.model.months[0], endOf(d)), n = all.length - 1, a = all.indexOf(p.from), b = all.indexOf(p.to);
      var part = function (i) { return n ? +(i / n * 100).toFixed(2) + "%" : "0%"; };
      var handle = function (k, i, label) { return '<input type="range" min="0" max="' + n + '" step="1" value="' + i + '" data-sc-end="' + k + '" aria-label="' + label + '" aria-valuetext="' + HM.monthLabel(all[i]) + '"' + (n ? "" : " disabled") + ">"; };
      var select = function (k, now, label, may) { return '<label class="ctl">' + label + '<select data-sc-list="' + k + '">' + all.filter(may).reverse().map(function (ym) { return '<option value="' + ym + '"' + (ym === now ? " selected" : "") + ">" + HM.monthLabel(ym) + "</option>"; }).join("") + "</select></label>"; };
      return '<div class="sc-period" role="group" aria-label="Period of the sales charts" data-sc-first="' + all[0] + '"><div class="sc-top"><p class="sc-words" role="status"><b data-sc-words>' + words(p) + "</b> <span data-sc-count>" + count(b - a + 1) + "</span></p>" +
        lastMonths(p) + "</div>" +
        '<div class="sc-line" style="' + stand(a, b, n) + '"><span class="sc-ticks" aria-hidden="true"><i class="on"></i>' + all.map(function (ym, i) { return '<i style="left:' + part(i) + '"' + (ym.slice(5) === "01" ? ' class="year"' : "") + "></i>"; }).join("") + "</span>" + handle("from", a, "First month") + handle("to", b, "Last month") + "</div>" +
        '<div class="sc-lists">' + select("from", p.from, "First month", function (ym) { return ym <= p.to; }) + select("to", p.to, "Last month", function (ym) { return ym >= p.from; }) + "</div></div>";
    }
    function endOf(d) { var last = d.model.months[d.model.months.length - 1]; return d.old && d.old.lastMonth > last ? d.old.lastMonth : last; }

    // ---- The tiles: the last month against the one before it, and the period's total of each book
    function tile(key, label, value, lines) { return '<div class="calm-kpi" role="listitem" data-sc-tile="' + key + '"><span class="l">' + esc(label) + '</span><span class="v' + (value === null ? " none" : "") + '">' + (value === null ? "No figure" : env.money(value)) + "</span>" + lines.filter(Boolean).map(function (t) { return '<span class="d">' + t + "</span>"; }).join("") + "</div>"; }
    // The change of a month: the pages' own for the picked channels, else two whole months of the same book.
    function change(v, r) {
      var said = function (then, ch, label) { return env.arrow(ch) + ' <span class="muted">against ' + env.money(then) + ", " + esc(env.dates(label)) + "</span>"; };
      if (r.kind === "none" || !env.compare() && v.id !== "home" && v.id !== "history") return "";   // these two have no "No comparison" to pick
      var b = month(v.id, v.d, add(r.month, -1), v.shown);
      // The same days of the month before are known for a channel, not for Shopee or Lazada alone.
      if (r.kind === "new" && sales(v.id) && v.shown.filter(function (x) { return x.platform; }).length !== 1) {
        var ns = tiles(v, r.month).tiles[0];
        if (ns.prior) return said(ns.prior.thenCents, ns.change, ns.prior.label);
      } else if (r.kind === "new" && v.id === "stores") {
        var c = HM.storeCompare(v.d.model, v.d.stores.views, r.month), s = c && c.rows.filter(function (x) { return x.name === v.pick; })[0];
        if (s && s.then !== null) return said(s.then, s.change, c.before);
      } else {
        if (r.partial) return esc(r.kind === "old" ? "Only partly in the old book, so not compared" : "Still running, so not compared with a whole month");
        if (b.kind === r.kind && !b.partial && !b.late) return said(b.total, b.total > 0 ? (r.total - b.total) / b.total : null, b.label);
      }
      if (b.kind === "old" && r.kind === "new") return esc("The month before is in the old book, so not compared");
      return esc(b.late ? "The month before starts late, so not compared" : b.partial ? "The month before is only partly in the old book, so not compared" : "No month before it to compare with");
    }
    function tilesHtml(v) {
      var r = v.rows[v.rows.length - 1], run = v.now.filter(function (x) { return x.partial || x.late; });
      return '<div class="calm-kpis sc-tiles" role="list">' + tile("month", r.label + (r.kind === "old" ? ", " + OLD_NAME.toLowerCase() : ""), r.total, [r.why ? esc(r.why) : change(v, r)]) +
        tile("period", words(v.p) + ", " + v.name, v.now.length ? sum(v.now, function (x) { return x.total; }) : null, [esc(ofMonths(v, v.now.length) + (v.now.length === 1 && v.rows.length === 1 ? " has" : " have") + " a figure"), run.map(function (x) { return esc("Counts " + x.label); }).join(", ")]) +
        (v.old.length ? tile("old", words(v.p) + ", " + OLD_NAME.toLowerCase(), sum(v.old, function (x) { return x.total; }), [esc(ofMonths(v, v.old.length) + ". Never added to the others.")]) : "") + "</div>";
    }

    // ---- The channel buttons, which are the legend too
    function chipsHtml(v) {
      if (v.chips.length < 2) return "";
      var one = function (chip, name, keys) { return '<button type="button" class="sc-chip" data-sc-only="' + esc(v.id + "|" + chip) + '" aria-pressed="' + (v.pick === chip) + '">' + keys.map(function (x) { return '<i class="xbc-key" style="--c:var(--xbc-' + x.colour + ')"></i>'; }).join("") + "<span>" + esc(name) + "</span></button>"; };
      return '<div class="sc-chips" role="group" aria-label="' + (v.solo ? "Store" : "Show one alone") + '">' + (v.solo ? "" : one("", "All together", [])) + v.chips.map(function (c) { return one(c, chipName(v.all, c), v.all.filter(function (x) { return x.chip === c; })); }).join("") + "</div>";
    }

    // ---- The exact table: the newest month first, then a total for each book
    function th(label, cls) { return '<th scope="col" class="n' + (cls || "") + '">' + esc(label) + "</th>"; }
    function td(html, cls) { return '<td class="n' + (cls || "") + '">' + html + "</td>"; }
    var NONE = '<span class="muted">No figure</span>', DASH = '<span class="muted">-</span>';
    function table(v) {
      var t = v.id === "trend" ? marginColumns(v) : partColumns(v), old = v.old.length > 0, lead = function (r) { return r.label + (r.kind === "old" && r.partial ? " (partly)" : ""); };
      var line = function (r) {
        return '<tr data-month="' + r.month + '"' + (r.month === env.month() && v.id !== "home" ? ' class="sel"' : "") + '><td data-v="' + r.month + '">' + esc(lead(r)) + "</td>" + t.cells(r) + (old ? td(r.kind === "old" ? env.money(r.total) : DASH) : "") + (t.last ? t.last(r) : "") + "</tr>";
      };
      return '<div class="scroll' + (v.id === "trend" ? " cx" + env.more().cls : "") + XC.away("sales-" + v.id) + '"><table data-tkey="sales-' + v.id + '" data-ttitle="' + esc(title(v) + ", " + words(v.p)) + '" data-own-period data-xtitle="' + esc(title(v) + ", " + words(v.p)) + '" data-xline="' + esc([v.name + ", S$ without GST."].concat(notes(v), missing(v, true) || []).join("\n")) + '"><thead><tr><th scope="col">Month</th>' + t.head + (old ? th(OLD_NAME) : "") + (t.lastHead || "") + "</tr></thead><tbody>" +
        v.rows.slice().reverse().map(line).join("") + '<tr class="total" data-sc-total="now"><td>' + esc(v.name + ", " + ofMonths(v, v.now.length)) + "</td>" + t.total + (old ? "<td></td>" : "") + (t.lastHead ? "<td></td>" : "") + "</tr>" +
        (old ? '<tr class="total" data-sc-total="old"><td>' + esc(OLD_NAME + ", " + ofMonths(v, v.old.length)) + "</td>" + t.blank + td(env.money(sum(v.old, function (r) { return r.total; }))) + (t.lastHead ? "<td></td>" : "") + "</tr>" : "") + "</tbody></table></div>";
    }
    function partColumns(v) {
      var many = v.shown.length > 1, keys = many ? v.shown.map(function (x) { return x.key; }) : [], some = v.now.length > 0;
      return { head: keys.map(function (k, i) { return th(v.shown[i].name); }).join("") + th(v.id === "market" || v.id === "stores" ? "Sales" : "Net sales"),
        cells: function (r) { var is = r.kind === "new"; return keys.map(function (k) { return td(is ? env.money(r.values[k]) : DASH); }).join("") + td(is ? env.money(r.total) + (r.own ? '<div class="small muted"><span data-xsub="Whose figure">' + esc(r.own) + "</span></div>" : "") : r.kind === "old" ? DASH : NONE); },
        total: keys.map(function (k) { return td(some ? env.money(sum(v.now, function (r) { return r.values[k]; })) : DASH); }).join("") + td(some ? env.money(sum(v.now, function (r) { return r.total; })) : NONE),
        blank: keys.map(function () { return "<td></td>"; }).join("") + "<td></td>" };
    }
    // Trend's columns: the figures of the Home tiles for each month, and whether Shopee and Lazada are final.
    function marginColumns(v) {
      var on = env.compare(), esales = v.groups.indexOf("esales") >= 0, KEYS = [["margin_before_fees", " x"], ["fees", ""], ["margin_after_fees", ""]], tot = function (k) { return sum(v.now, function (r) { return r.tile[k].cents; }); }, pct = function (x) { return x === null ? "n/a" : HM.formatPct(x); };
      var some = v.now.length > 0, ns = some ? tot("net_sales") : 0, status = function (r) { return r.kind !== "new" ? "" : r.home.status.length ? r.home.status.map(function (s) { return s.state === "final" ? '<span class="muted small">' + esc(s.platform) + " final</span>" : '<span class="pill warn">' + esc(s.platform) + " provisional</span>"; }).join(" ") : '<span class="muted small">No marketplace sales</span>'; };
      return { head: th("Net sales") + (on ? th("Month before", " x") + th("Change") : "") + th("Margin before fees", " x") + th("Platform fees") + th("Margin after fees") + th("After fees %"),
        cells: function (r) {
          if (r.kind !== "new") return td(r.kind === "old" ? DASH : NONE) + (on ? td(DASH, " x") + td(DASH) : "") + td(DASH, " x") + td(DASH) + td(DASH) + td(DASH);
          var n = r.tile.net_sales, p = n.prior;
          return td(env.money(n.cents)) + (on ? td(p ? env.money(p.thenCents) : "n/a", " x") + td(p ? HM.moneyDeltaText(p.deltaCents) + ' <span data-xsub="Change %" data-xnum>' + env.arrow(n.change) + "</span>" : "n/a") : "") +
            KEYS.map(function (k) { return td(env.money(r.tile[k[0]].cents), k[1]); }).join("") + td(pct(r.tile.margin_after_fees.pctOfSales));
        },
        last: esales ? function (r) { return "<td>" + status(r) + "</td>"; } : null, lastHead: esales ? '<th scope="col">Status</th>' : "",
        total: td(some ? env.money(ns) : NONE) + (on ? '<td class="x"></td><td></td>' : "") + KEYS.map(function (k) { return td(some ? env.money(tot(k[0])) : DASH, k[1]); }).join("") + td(some ? pct(ns > 0 ? tot("margin_after_fees") / ns : null) : DASH),
        blank: "<td></td>" + (on ? '<td class="x"></td><td></td>' : "") + '<td class="x"></td><td></td><td></td><td></td>' };
    }

    // ---- The charts. A mark opens its month; what its tip says is in the table too.
    function said(v, r) { return (r.kind === "old" ? OLD_NAME : v.name) + ", " + r.label + (r.partial ? r.kind === "old" ? ", only partly in the old book" : ", still running" : ""); }
    function columns(v, id, label, axis, f) {
      var end = v.old.length ? oldEnd(v.id, v.d) : "";
      return XC.columns({ id: id, label: label, axis: axis, items: v.rows.map(function (r, i) {
        var x = f(r);
        return { key: r.month, name: SHORT[+r.month.slice(5) - 1], under: r.month.slice(0, 4), cut: i > 0 && v.rows[i - 1].month === end,
          part: r.partial, open: open[v.id] === r.month, tip: x.tip, none: x.none, segs: x.segs, figure: x.figure };
      }) });
    }
    /* The line under a chart's heading: its highest and lowest whole month, and the month that is not whole. rows are of one book
     * only, and with both books in the chart it says which months it means, so a taller column of the other one is no riddle. */
    function inWords(rows, value, show, lead) {
      var has = rows.filter(function (r) { return value(r) !== null; }), whole = has.filter(function (r) { return !r.partial && !r.late; }), part = has.filter(function (r) { return r.partial || r.late; }).pop(), out = [];
      var by = whole.slice().sort(function (a, b) { return value(b) - value(a) || at(b.month) - at(a.month); }), top = by[0], low = by[by.length - 1];
      if (whole.length > 1) out.push("the highest whole month is " + top.label + " with " + show(value(top)) + ", the lowest " + low.label + " with " + show(value(low)) + ".");
      if (whole.length === 1) out.push(top.label + ", the only whole month, has " + show(value(top)) + ".");
      if (part) out.push(part.label + (part.kind === "old" ? ", only partly in the old book" : part.partial ? ", still running" : ", not a whole month") + ", has " + show(value(part)) + ".");
      var text = out.length ? lead + out.join(" ") : "No month of this period has a figure.";
      return '<p class="sc-said">' + esc(text.charAt(0).toUpperCase() + text.slice(1)) + "</p>";
    }
    function salesLine(v) { return inWords(v.now.length ? v.now : v.old, function (r) { return r.total; }, env.money, !v.old.length ? "" : v.now.length ? "After the old book: " : OLD_NAME + ": "); }
    function marginLine(v) { return inWords(v.now, function (r) { return r.tile.margin_after_fees.pctOfSales; }, function (x) { return HM.formatPct(x); }, ""); }
    function salesChart(v) {
      return columns(v, "sales-" + v.id, title(v), XC.money, function (r) {
        if (r.kind === "none") return { none: "No figure", tip: ["No figure", v.name + ", " + r.label, r.why, NOT_ZERO] };
        var tip = [env.money(r.total), said(v, r)];
        if (r.kind === "old") return { tip: tip.concat("Never added to the months of all channels"), figure: XC.money(r.total), segs: [{ v: r.total, c: "old" }] };
        if (r.own) tip.push(r.own);
        return { tip: tip.concat(v.shown.length > 1 ? v.shown.map(function (x) { return x.name + " " + env.money(r.values[x.key]); }) : []), figure: XC.money(r.total), segs: v.shown.map(function (x) { return { v: r.values[x.key], c: x.colour }; }) };
      });
    }
    function noMargin(r) { return r.kind !== "new" || r.tile.margin_after_fees.pctOfSales === null; }
    function marginChart(v) {
      return columns(v, "sales-margin", "Margin after fees, % of net sales", function (n) { return Math.round(n * 100) + "%"; }, function (r) {
        var m = r.kind === "new" ? r.tile.margin_after_fees : null;
        if (noMargin(r)) return { none: "No figure", tip: ["No figure", v.name + ", " + r.label, m ? "There are no net sales to measure it by." : r.kind === "old" ? "The margin of the old book is on the History page." : r.why, NOT_ZERO] };
        return { tip: [HM.formatPct(m.pctOfSales), "Margin after fees, " + said(v, r), env.money(m.cents) + " of " + env.money(r.total)], figure: HM.formatPct(m.pctOfSales, 1), segs: [{ v: m.pctOfSales, c: v.shown.length === 1 ? v.shown[0].colour : "rest" }] };
      });
    }
    function legend(v) {
      var run = v.now.filter(function (r) { return r.partial; })[0], items = [];
      if (v.old.length) items.push({ c: "old", text: OLD_NAME });
      if (v.old.length && v.p.to > oldEnd(v.id, v.d)) items.push({ look: "line", text: "The old book ends here" });
      if (run) items.push({ look: "part", c: "rest", text: run.label + ", still running" });
      if (v.old.some(function (r) { return r.partial; })) items.push({ look: "part", c: "old", text: "Only partly in the old book" });
      if (v.rows.some(function (r) { return r.kind === "none" || v.id === "trend" && noMargin(r); })) items.push({ look: "none", text: "No figure" });
      return items.length ? XC.legend(items) : "";
    }
    // The month that was pressed: its channels beside each other.
    function detail(v) {
      var r = v.rows.filter(function (x) { return x.month === open[v.id]; })[0];
      if (!r) return "";
      return '<div class="sc-month" data-sc-month="' + r.month + '"><h4>' + esc(r.label + (r.kind === "old" ? ", " + OLD_NAME.toLowerCase() : "")) + "</h4>" + (r.kind === "none" ? "<p>" + esc("No figure. " + r.why + " " + NOT_ZERO) + "</p>" : r.kind === "old" ? "<p>" + esc(env.money(r.total) + " in the MG and JBM shops together. The old book does not have them apart.") + "</p>"
        : XC.rows({ id: "sales-" + v.id + "-month", label: r.label, items: v.shown.map(function (x) { return { key: x.key, name: x.name, value: env.money(r.values[x.key]), segs: [{ v: r.values[x.key], c: x.colour }], part: r.partial, tip: [env.money(r.values[x.key]), x.name + ", " + r.label] }; }) })) + "</div>";
    }

    function title(v) { return { home: "Net sales by month", summary: "Net sales by month", trend: "Net sales and margin by month", market: "Shopee and Lazada sales by month", stores: "Store sales by month", history: "MG and JBM by month, both books" }[v.id]; }
    function notes(v) {
      var first = v.d.model.months[0], online = sales(v.id) && v.shown.some(function (x) { return x.key !== "mg" && x.key !== "jbm"; }), run = v.now.filter(function (r) { return r.partial; }), part = v.old.filter(function (r) { return r.partial; }), out = [];
      if (v.id === "trend") out.push("Platform fees are marketplace fees only: other channels' fees are not in AutoCount.");
      if (v.old.length) out.push("The months up to " + HM.monthLabel(v.old[v.old.length - 1].month) + " come from the old book: the MG and JBM shops only, without GST. They are never added to the later months, nor compared with them.");
      if (v.p.from < first && online) out.push(before(v.d, v.shown));
      if (part.length) out.push(part.map(function (r) { return r.label; }).join(", ") + (part.length > 1 ? " are" : " is") + " only partly in the old book.");
      run.forEach(function (r) { out.push(HM.monthLabel(r.month) + " still runs: it counts " + r.label + "."); });
      return out;
    }
    /* The months of the old book that are not in the chart, though its period and channels hold them -> the short line that stands in plain sight
     * under the chart, and with whole = true the reason too, for the box and for Excel. "" when nothing is missing. */
    function missing(v, whole) {
      if (!sales(v.id) || inOld(v.shown) !== "yes" || v.p.from >= v.d.model.months[0] || v.d.oldState === "in") return "";
      return v.d.oldState === "loading" ? "The old book is still loading: its months show by themselves when it is in." : ("The old book could not be loaded. " + (whole || /^Reference: /.test(v.d.oldNote) ? v.d.oldNote || "" : "")).trim();
    }
    function missingHtml(v) { var t = missing(v); return t && '<p class="note" data-keep>' + esc(t) + "</p>"; }
    function how(v) {
      var net = "net sales (ex-GST, after vouchers and discounts, returns as minus) per calendar month, vouchers on no item included.", out = [];
      if (v.id === "trend") out.push("net sales = item lines after vouchers (returns as minus) + vouchers on no item; margin before fees = net sales - cost; margin after fees = margin before fees + platform fees (costs are minus); after fees % = margin after fees / net sales." +
        (env.compare() ? " Month before = the earlier month's net sales; for a month to date, the same days of the month before on item lines only; change = net sales - month before." : "") +
        (v.now.length ? " Here: " + v.now.map(function (r) { var part = function (k) { return ((r.tile[k].how.split(" Here: ")[1] || "").split("; ")[0]); }; return r.label + ": " + [part("margin_after_fees"), part("net_sales")].filter(Boolean).join("; "); }).join(" | ") + "." : ""));
      else out.push(v.id === "market" ? "sales = net sale ex-GST after vouchers and returns, as on the month cards." : v.id === "stores" ? "sales = till and order sales ex-GST after discounts, returns as minus, as in the table of all months by store." : net);
      out.push("The total of a period adds up the months that have a figure, and says how many. A month without one is left out, never counted as zero.");
      return env.how(notes(v).concat(missing(v, true) === missing(v) ? [] : missing(v, true), out, env.notes(v.id, v.now.map(function (r) { return r.month; }), v.groups)));
    }

    // The numbers of the period in words, for Home: there is no room for tiles beside the table of the channels.
    function inOneLine(v) {
      var both = [v.now.length ? words(v.p) + ", " + v.name + ": " + env.money(sum(v.now, function (x) { return x.total; })) + ". " + ofMonths(v, v.now.length) + " have a figure." : "", v.old.length ? OLD_NAME + ": " + env.money(sum(v.old, function (x) { return x.total; })) + ". " + ofMonths(v, v.old.length) + ", never added to the others." : ""];
      return '<p class="note">' + esc(both.filter(Boolean).join(" ")) + "</p>";
    }
    // What stands beside Home's table: the chart or the exact table, the last months to pick, and the rest under "How this is worked out".
    // The line to pick any two months and one channel alone are on Sales & margin, with the same period.
    function short(v, chart) {
      return '<div class="sc" data-sales="' + v.id + '"><div class="xb-title"><h2>' + esc(title(v)) + '</h2><span class="sc-now">' + esc(words(v.p)) + "</span>" + lastMonths(v.p) + "</div>" + table(v) + (chart ? '<div class="sc-charts">' + salesChart(v) + legend(v) + salesLine(v) + detail(v) + "</div>" : "") + inOneLine(v) +
        missingHtml(v) + '<div class="xb-end">' + how(v) + '<div class="tbar-r">' + XC.viewSwitch("sales-" + v.id) + "</div></div></div>";
    }
    function html(id) {
      var v = look(id), key = "sales-" + id, chart = XC.view(key) === "chart", bar = (id === "trend" && !chart ? env.more().button : "") + XC.viewSwitch(key);
      if (!v.all.length) return "";
      if (id === "home") return short(v, chart);
      if (id === "trend") v.now.forEach(function (r) { r.home = tiles(v, r.month); r.tile = {}; r.home.tiles.forEach(function (t) { r.tile[t.key] = t; }); });
      return '<div class="sc" data-sales="' + id + '"><div class="sc-head"><h2>' + esc(title(v)) + '</h2><span class="small muted">' + esc(v.name) + " \u00b7 S$ without GST</span></div>" + (id === "market" ? '<p class="sc-same">' + esc(words(v.p) + ", the period picked above.") + "</p>" : control(v.p)) +
        tilesHtml(v) + chipsHtml(v) + '<div class="tbar' + (chart ? " xb-title" : "") + '"><h3>' + esc(v.name + ", " + words(v.p)) + '</h3><div class="tbar-r">' + bar + "</div></div>" + table(v) +
        (chart ? '<div class="sc-charts">' + (id === "trend" ? "<h4>Net sales</h4>" : "") + salesLine(v) + salesChart(v) + (id === "trend" ? "<h4>Margin after fees, % of net sales</h4>" + marginLine(v) + marginChart(v) : "") + legend(v) + detail(v) + "</div>" : "") +
        missingHtml(v) + how(v) + "</div>";
    }

    // ---- Presses. Only the charts are drawn again; the rest of the page stays as it is.
    function refresh() { if (root) env.hold(function () { Array.prototype.forEach.call(root.querySelectorAll("[data-sales]"), function (e) { e.outerHTML = html(e.getAttribute("data-sales")); }); }); }
    function mount(where) {
      root = where;
      IDS.forEach(function (id) {
        var on = { pick: function (ym) { open[id] = open[id] === ym ? "" : ym; refresh(); }, view: refresh };
        XC.listen(root, "sales-" + id, on);
        if (id === "trend") XC.listen(root, "sales-margin", on);
      });
      var near = function (e, sel) { return e.target.closest ? e.target.closest(sel) : null; };
      root.addEventListener("click", function (e) {
        var b = near(e, "[data-sc-last]"), c = near(e, "[data-sc-only]");
        if (b) { per.last(b.getAttribute("data-sc-last")); refresh(); }
        if (c) { var k = c.getAttribute("data-sc-only").split("|"); only[k[0]] = only[k[0]] === k[1] ? "" : k[1]; refresh(); }
      });
      // A handle says its month while it moves; the charts follow when it is let go. It never passes the other one.
      root.addEventListener("input", function (e) {
        var h = near(e, "[data-sc-end]");
        if (!h) return;
        var box = h.closest(".sc-period"), v = ends(box);
        if (v[0] > v[1]) { h.value = h.getAttribute("data-sc-end") === "from" ? v[1] : v[0]; v = ends(box); }
        var p = { from: add(box.getAttribute("data-sc-first"), v[0]), to: add(box.getAttribute("data-sc-first"), v[1]) };
        h.setAttribute("aria-valuetext", HM.monthLabel(h.getAttribute("data-sc-end") === "from" ? p.from : p.to));
        box.querySelector("[data-sc-words]").textContent = words(p); box.querySelector("[data-sc-count]").textContent = count(v[1] - v[0] + 1);
        box.querySelector(".sc-line").style.cssText = stand(v[0], v[1], +h.max);
      });
      root.addEventListener("change", function (e) {
        var h = near(e, "[data-sc-end]"), s = near(e, "[data-sc-list]"), p = per.get();
        if (h) { var box = h.closest(".sc-period"), v = ends(box), first = box.getAttribute("data-sc-first"); per.own(add(first, v[0]), add(first, v[1])); refresh(); }
        if (s) { p[s.getAttribute("data-sc-list")] = s.value; per.own(p.from, p.to); refresh(); }
      });
    }
    function ends(box) { return ["from", "to"].map(function (k) { return +box.querySelector('[data-sc-end="' + k + '"]').value; }); }

    // What the sale of a channel group is made of in one month, for a bar beside its name: Shopee and Lazada apart, as in the chart.
    function made(ym, key, cents) {
      var d = env.data(), all = parts("home", d), r = month("home", d, ym, all), own = all.filter(function (x) { return x.groups.length === 1 && x.groups[0] === key; });
      return r.kind === "new" && own.length ? own.map(function (x) { return { v: r.values[x.key], c: x.colour }; }) : [{ v: cents, c: "other" }];
    }
    return { html: html, mount: mount, refresh: refresh, period: per, made: made };
  }

  return { LAST: LAST, CHOICES: CHOICES, period: period, make: make };
});
