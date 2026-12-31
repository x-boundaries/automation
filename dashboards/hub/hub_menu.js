/* XB Performance Hub: the menu of the Hub (#292 row 134), the one place that knows its pages, tabs, views and addresses.
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py. Pure: no network, no DOM, no clock. Tests: tests/test_hub_menu.py.
 *
 * Sales & margin has five tabs. Two of them hold more than one view, with a row of buttons under the tabs. A view keeps its own id,
 * so everything that goes by the view on screen (files, filters, Excel names, Ask Claude, the address) goes by that id, whichever tab it stands in.
 *   view(word)            -> the view of the word after "#sales-": a view, a tab, or a view that was taken away (OLD). Another word: Summary.
 *   moved(word)           -> the page to open for a view that is gone, "" for any other word.
 *   tab(view)             -> the tab a view stands in; name(view) -> its name in words, on the page and in an Excel file.
 *   dated(view)           -> does the picked month of the page belong in the name of its Excel file?
 *   tabsHtml(view, check, esc), viewsHtml(view, check, esc) -> the two rows. check: what to look at this month (HM.dataChecks), or null.
 *   otherHtml(view, text, esc) -> the plain line at the foot of a view that leads to another one.
 *   pages(consignment)    -> the pages of the band. Consignment is left out only when its list was read and holds no month:
 *                            while it loads, and when it or a month of it could not be read, the tab stands there and its page says so.
 */
(function (root) {
  "use strict";
  var CONSIGN = "consign";
  var PAGES = [{ id: "home", label: "Home" }, { id: "report", label: "Marketplace report", short: "Market" }, { id: "sales", label: "Sales & margin", short: "Sales" }, { id: "buying", label: "Buying" },
    { id: CONSIGN, label: "Consignment", short: "Consign" }, { id: "inputs", label: "Inputs" }];
  // [view, its button where a tab has several, its name where the button is not enough]
  var TABS = [
    { id: "summary", label: "Summary", aria: "Months of the summary", views: [["summary", "From August 2026"], ["history", "Before August 2026"]] },
    { id: "top", label: "Top sellers" }, { id: "items", label: "Items and brands" }, { id: "stores", label: "Stores" },
    { id: "checks", label: "Checks", aria: "Checks", views: [["compare", "Against AutoCount"], ["issues", "Data issues"], ["orders", "Order lookup"], ["books", "Monthly workbooks"]] }
  ];
  var OLD = { trend: "summary" };                       // "Trend and fees" is part of Summary now
  var MOVED = { net: "report" };                        // a view that is gone, and the page that has its figures: "Marketplace net sales"
  var NO_MONTH = ["history", "stores", "orders"];

  TABS.forEach(function (t) { t.views = t.views || [[t.id, t.label]]; });
  function has(t, view) { return t.views.some(function (v) { return v[0] === view; }); }
  function view(word) {
    if (Object.prototype.hasOwnProperty.call(OLD, word)) return OLD[word];
    if (TABS.some(function (t) { return has(t, word); })) return word;
    var t = TABS.filter(function (x) { return x.id === word; })[0];
    return t ? t.views[0][0] : TABS[0].views[0][0];
  }
  function moved(word) { return Object.prototype.hasOwnProperty.call(MOVED, word) ? MOVED[word] : ""; }
  function tab(v) { return TABS.filter(function (t) { return has(t, v); })[0]; }
  function name(v) { return v === "summary" ? "Summary" : tab(v).views.filter(function (x) { return x[0] === v; })[0][1]; }
  function dated(v) { return NO_MONTH.indexOf(v) < 0; }

  var PILL = '<span class="pill warn">To check</span>';
  // plat: the platform to open the list on, "" for none.
  function button(v, label, now, mark, plat) { return '<button type="button" data-sub="' + v + '"' + now + (mark && plat ? ' data-plat="' + plat + '"' : "") + ">" + label + (mark ? " " + PILL : "") + "</button>"; }
  // The mark stands on the tab, and inside it on the view that has the list.
  function tabsHtml(v, check, esc) {
    var on = tab(v);
    return '<nav class="subtabs" aria-label="Sales and margin views">' + TABS.map(function (t) { return button(t.id, esc(t.label), t === on ? ' aria-current="page"' : "", check && has(t, "issues") && t !== on); }).join("") + "</nav>";
  }
  function viewsHtml(v, check, esc) {
    var t = tab(v);
    return t.views.length < 2 ? "" : '<div class="seg hub-views" role="group" aria-label="' + esc(t.aria) + '">' + t.views.map(function (x) { return button(x[0], esc(x[1]), ' aria-pressed="' + (x[0] === v) + '"', check && x[0] === "issues", check && esc(check.openOn)); }).join("") + "</div>";
  }
  // list: what hub_consignment.js months() read from the night's list. "not_ready" without a fault is the list with no month in it.
  function pages(consignment) {
    var l = consignment && consignment.list, none = !!l && l.state === "not_ready" && !l.failed && !l.missing.length;
    return PAGES.filter(function (p) { return p.id !== CONSIGN || !none; });
  }

  // A line that leads to another view of Sales & margin. It is no warning, so it has no data-keep.
  function otherHtml(v, text, esc) { return '<p class="note other"><button type="button" class="linkbtn" data-sub="' + v + '">' + esc(name(v)) + "</button> " + esc(text) + "</p>"; }

  var api = { PAGES: PAGES, TABS: TABS, view: view, moved: moved, tab: tab, name: name, dated: dated, tabsHtml: tabsHtml, viewsHtml: viewsHtml, otherHtml: otherHtml, pages: pages };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubMenu = api;
})(typeof self !== "undefined" ? self : this);
