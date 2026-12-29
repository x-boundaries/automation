/* XB Performance Hub: where each figure comes from, and how it is checked (#292 row 217, INT-AUT292-051 and -054).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js, hub_shopify.js and hub_fees.js. The page draws it
 * as #how, and every page leads to its own rows there (#how-<row id>).
 *
 * FIGURES  one row per figure: { id, name, names: its titles on the pages, what, from, gst, age, against: what it is compared with,
 *          open: what is not proven, fails: what a reader sees when the check fails or has not run }. These words say how the code
 *          works, so they change with it. How things stand today is never in them.
 * LANES    the picture: the systems, the check and the rows it holds. VIEWS: the rows that each page leads to.
 * states(p) -> { row id: { level: ok, info (some of it still open), idle (compared with nothing) or warn, word, now } }: how things
 *   stand, worked out from the files that were read. No check is called done here because somebody typed so.
 * months(p) -> { columns: [{ id, name }], rows: [{ month, label, cells: [{ level, word }] }] }: what is compared so far, newest month first.
 * html(p, { pick, back, phone }) -> the page; pick = the row the reader came for; back = the name of the page they came from, for its button;
 *   phone: each row then shows its name and state, and the rest at a press, but for the picked one. linksHtml(view) -> the line under a page that leads here.
 *
 * p = { now: the time, with its offset; files: XBHubHome.files(), with their keys; sg: XBHubMarketplace.shared(); shopify: XBHubShopify.read();
 *   feed: XBHubFigures' feed; shopeeTo: from the weekly file; payments, exports: { data, line }, or null without that file; costs: as the
 *   Marketplace report takes them, or null when they are not set up; loads: { file key: "in", "loading" or "failed" } }.
 * Pure: no DOM, no network, no clock. Pairs with hub_sources.css. Tests: tests/test_hub_sources.py.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports;
  var api = node ? factory(require("./hub_metrics.js"), require("./hub_shopify.js"), require("./hub_fees.js")) : factory(root.XBHubMetrics, root.XBHubShopify, root.XBHubFees);
  if (node) module.exports = api;
  else root.XBHubSources = api;
})(typeof self !== "undefined" ? self : this, function (HM, HS, FE) {
  "use strict";
  var MARKET = ["Shopee", "Lazada"], SHOPS = "Stores, wholesale and Metro", SHOWN = 12;
  var NO_GST = "Without GST.", UNITS = "Units, no money.";
  var LATE_LINE = "Nothing of that night is used: the last good figures stay, and Home says that the file is late.";

  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function and(list) { return list.length < 2 ? list.join("") : list.slice(0, -1).join(", ") + " and " + list[list.length - 1]; }
  // A limit in minutes, as words: "26.5 hours", "9 days".
  function late(kind) { var m = HM.DEFAULTS.late[kind]; return "Late after " + (m % 1440 ? m / 60 + " hours." : m / 1440 + " days."); }
  function day(iso) { return +iso.slice(8, 10) + " " + HM.monthLabel(iso.slice(0, 7)); }
  function sgt(t) { return new Date(Date.parse(t) + 8 * 36e5).toISOString(); }
  function time(t) { var s = sgt(t), h = +s.slice(11, 13); return day(s) + ", " + (h % 12 || 12) + ":" + s.slice(14, 16) + (h < 12 ? " am" : " pm"); }
  function count(n, one, many) { return n.toLocaleString("en-SG") + " " + (n === 1 ? one : many); }

  var SALES = ["Net sales", "Net sale", "Sales", "Price", "Discounts", "Returns", "Share", "Month before", "Change", "Sales vs prev", "Last 6 months", "Same month a year before"];
  var FIGURES = [
    { id: "shops", name: "Sales in the stores, wholesale and Metro", names: SALES.concat("MG and JBM stores now: net sales"),
      what: "What customers paid for the goods, after discounts and returns.", from: "AutoCount: receipts, invoices and credit notes.", gst: NO_GST, age: "New every night. " + late("nightly"),
      against: "AutoCount's own lines, every night: each month and channel must add up to them, to the cent.",
      open: "Not compared with the card machines, the cash count or the bank. A sale keyed wrongly in AutoCount is wrong here too.",
      fails: LATE_LINE + " If the files do not fit each other when the Hub opens, it shows no figure at all and says so." },
    { id: "market", name: "Sales on Shopee and Lazada", names: SALES,
      what: "What buyers paid for the goods, and what the platform pays for its own vouchers, after our discounts and returns.",
      from: "SiteGiant: its payment reports and its return list, order by order. AutoCount for the months before those, and for orders without a payout yet.", gst: "Without GST. SiteGiant's amounts have it, so it comes off here.",
      age: "New once a week. " + late("weekly"),
      against: "AutoCount, order by order: each difference gets its reason. An order is Confirmed once it is paid out, its return days are over, no return is open, and AutoCount agrees or the reason is known. Shopee also against Shopee's own income and balance files.",
      open: "Lazada is not compared with Lazada's own report. AutoCount's months and new orders are compared with nothing, and can read too high until their returns are in.",
      fails: "Shopee and Lazada show AutoCount's figures on every page, and a line there says so, with a reference when the file did not add up." },
    { id: "fees", name: "Shopee and Lazada fees", names: Object.keys(FE.KINDS).map(function (k) { return FE.KINDS[k].name; }).concat("All fees", "Platform fees", "Total expenses (net)", "Expenses as % of sales"),
      what: "What the platforms take off each order. Other channels have no fees on the Hub.", from: "SiteGiant's payment reports. AutoCount for orders without a payout yet.", gst: NO_GST, age: "New once a week, with the sales. " + late("weekly"),
      against: "The payout in the same report: the sale of each order, less its fees, must be its payout, to the cent.",
      open: "Which item of an order an affiliate commission, a shipping cost or a correction belongs to is our own estimate. The order's total is not.",
      fails: "The fees are AutoCount's, under AutoCount's own names, and the page says so." },
    { id: "payout", name: "From payout to margin", names: ["Column in the report", "Total", "Shopee", "Lazada"],
      what: "The way from the platforms' payout to our net sales and margin.", from: "SiteGiant's payment reports. The cost is AutoCount's.", gst: "With GST down to the line GST, without it below that line.", age: "New once a week. " + late("weekly"),
      against: "The net sales and the margin of the other pages: the steps must lead to them, to the cent.", open: "Only orders that are in SiteGiant's payment reports are in it.", fails: "The tab does not show the steps, and a line gives the reference. The other pages are not affected." },
    { id: "export", name: "From order export to net sales", names: ["Shopee", "Lazada", "Refunds"],
      what: "Why the total of SiteGiant's order export is not our net sales.", from: "SiteGiant's order export, return list and payment reports.", gst: "With GST. The last line is without it.", age: "New once a week. " + late("weekly"),
      against: "Our net sales: the steps must lead to them, to the cent.", open: "What no file explains stands in a line of its own, No reason found.", fails: "The tab does not show the steps, and a line gives the reference. The other pages are not affected." },
    { id: "shopify", name: "Sales on Shopify", names: SALES.concat("Shopify difference", "To add", "Amount"),
      what: "What customers paid in the web shop for the goods, after discounts and returns, without shipping.", from: "AutoCount, put right with what differs from Shopify's own orders.", gst: NO_GST, age: "New every night, and checked every morning. " + late("nightly"),
      against: "Shopify's own orders, one by one, every morning. An order that is less than 10 cents off is left as rounding, at most S$1.00 in a month.",
      open: "Shopify's payment fees are in no figure of the Hub.", fails: "The sales are AutoCount's, and a line on the page says why. A check more than " + HS.OLDEST_DAYS + " days old is not used." },
    { id: "units", name: "Units sold", names: ["Units", "Qty", "Units sold", "Units before", "Qty vs prev"],
      what: "Pieces sold, after returns.", from: "AutoCount. For Shopee and Lazada, SiteGiant's orders and return list.", gst: UNITS, age: "As the sales of the channel.",
      against: "The same checks as the sales. The items and the orders must have the same units for each day, channel and item.", open: "Not compared with what the shops and the warehouse handed out.", fails: "As for the sales of the channel." },
    { id: "orders", name: "Orders", names: ["Orders", "Still open", "Waiting for", "Status"],
      what: "The orders behind the figures, and whether an order can still change.", from: "SiteGiant for Shopee and Lazada, AutoCount for every other channel.", gst: "Without GST. On an order's card, SiteGiant's lines are with GST and say so.", age: "As the sales of the channel.",
      against: "The items: the orders of each day, channel and item must add up to them, to the cent.", open: "A Shopify order that changed in AutoCount after the morning's check keeps AutoCount's figure until the next one.",
      fails: "Order lookup says that the orders could not be loaded. The sales on the other pages stay." },
    { id: "cost", name: "Cost", names: ["Cost"],
      what: "What the goods that were sold cost us.", from: "AutoCount's stock cost. Where a receipt from an overseas supplier was booked too low, the missing part is added.", gst: NO_GST, age: "New every night. " + late("nightly"),
      against: "The cost AutoCount has now, every night, for each month that is final: to the cent.", open: "The purchase prices keyed into AutoCount are not compared with the suppliers' invoices here. A small part of what is added for overseas suppliers is an estimate.",
      fails: "The month keeps its figures; only Shopee and Lazada take the new cost, with the next weekly file. Data issues, and the notes under the margins, name the month and by how much its cost moved." },
    { id: "margin", name: "Profit and margin", names: ["Profit", "Margin", "Margin %", "Margin before fees", "Net profit", "Profit before fees", "Profit after fees", "Margin after fees", "After fees %", "Margin before fees vs prev", "AutoCount margin", "MG and JBM stores now: margin %"],
      what: "What is left of the sales after the cost, and after the fees.", from: "Worked out here: sales, less cost, less fees.", gst: NO_GST, age: "As the sales, the cost and the fees.",
      against: "Nothing of its own. It is as good as the sales, the cost and the fees it is made of.", open: "Ads, campaign packages and Lazada's programme fee come off in the Marketplace report only. Card fees, rent and staff come off nowhere.",
      fails: "An item without a cost shows \"No cost\" and no margin, never 0. The lines on the sales and the fees count here too." },
    { id: "stock", name: "Stock now", names: ["Stock now", "Weeks of cover", "Weeks left", "Items"],
      what: "Units on hand, and how long they last.", from: "AutoCount's stock movements.", gst: UNITS, age: "New every hour. " + late("hourly") + " Buying shows last night's close.",
      against: "AutoCount's own balance: every movement added up, for every item and place, at each run. One difference, and the run is not used.", open: "Not compared with a count on the shelf. Goods that nobody has keyed in or out yet are not in it.",
      fails: "The last good stock stays, and Home says that the file is late." },
    { id: "days", name: "Days in stock and speed", names: ["Days in stock", "Days without stock", "Sold out on", "Sold per day", "Sell-through", "Sales missed", "Of which negative"],
      what: "On which days an item was there to sell, and how fast it sold on them.", from: "AutoCount's stock movements and sales.", gst: UNITS, age: "New every night. " + late("nightly"),
      against: "The same movements as Stock now, which must add up to AutoCount's balance.", open: "Sales missed is our estimate of what more could have sold.", fails: "The Buying page that needs it shows no figure and says why." },
    { id: "po", name: "On order", names: ["On order", "Open PO", "PO ordered", "PO received", "PO open"],
      what: "Units on purchase orders, and what has not arrived.", from: "AutoCount's purchase orders and goods received.", gst: UNITS, age: "New every night. " + late("nightly"),
      against: "Nothing. What is open is worked out from the lines of each order.", open: "An order that will never arrive counts as on order until it is closed in AutoCount.", fails: "What is on order is not shown, and a line says that the purchase orders could not be loaded." },
    { id: "suggest", name: "Order suggestion", names: ["Suggestion: order", "Suggestion: split", "Suggestion: share", "Suggestion: target demand", "Base season, full", "Base, full season", "Sold in base (actual)", "In stock 1 to 30 days"],
      what: "How many units to order for a coming season. The buyer decides.", from: "Worked out here from past sales, days in stock, stock now and what is on order.", gst: UNITS, age: "As those figures.",
      against: "Nothing yet: it looks ahead. Later weeks have to prove it.", open: "All of it is an estimate.", fails: "There is no suggestion, and the page says which figures are missing." },
    { id: "consign", name: "Consignment units", names: ["Sold", "Returns", "Stock issues", "Late units", "Total"],
      what: "How many units of each vendor's items moved in a month.", from: "AutoCount: sales, returns and stock issues.", gst: UNITS, age: "New every night. A month that is final does not change. " + late("nightly"),
      against: "Its own totals: every vendor, item and month must add up. The file of a final month must be the one that was made then.", open: "Not compared with the vendors' own counts. Items without one clear vendor stand apart, under items to fix.", fails: "The month is not shown, and the page says so." },
    { id: "old", name: "Old AutoCount book", names: ["Old book: sales", "Old book: margin %"],
      what: "Sales, cost and margin of the MG and JBM stores before August 2026.", from: "The reports of the old AutoCount book, February 2023 to July 2026.", gst: NO_GST, age: "Read once. The old book does not change.",
      against: "The reports' own totals: to 1 cent when the file was made, and each month and year again whenever the Hub opens it, to the cent.", open: "Only those two stores are in it. Not compared with anything outside that book.", fails: "History shows no figure and says why." },
    { id: "marketing", name: "Marketing costs", names: ["Shopee ads", "Shopee campaign packages", "Lazada's programme fee", "Marketing costs together", "Profit after fees and marketing", "Margin after fees and marketing"],
      what: "What we spend on ads and campaigns on Shopee and Lazada.", from: FE.COST_FILE.name.charAt(0).toUpperCase() + FE.COST_FILE.name.slice(1) + ", or the platform's own monthly file. Each cost names its own. They are kept in a Google Sheet.", gst: NO_GST, age: "New once a month, typed in by hand.",
      against: "Nothing here. The person who adds a month compares it with the file.", open: "A figure that is not final says up to which day it goes, and why. Vouchers that we repay to the platforms are in no figure.", fails: "One row that is not right stops all of them: the report shows no marketing cost and names the row." },
    { id: "targets", name: "Sales targets", names: [],
      what: "What we want to sell each month on each channel.", from: "Typed on the Sales targets tab, and kept in a Google Sheet.", gst: NO_GST, age: "Read when the Hub opens.",
      against: "Nothing: a target is a decision, not a count.", open: "The sales beside a target are the ones above, with the same checks.", fails: "The tab says that the targets could not be loaded, and shows none." }
  ];
  var LANES = [
    { from: ["AutoCount"], check: "Every month and channel added up again, to the cent, every night", rows: ["shops"] },
    { from: ["SiteGiant", "AutoCount", "Shopee's own files"], check: "Each order against AutoCount, and Shopee against its own files", rows: ["market", "fees", "payout", "export"] },
    { from: ["AutoCount", "Shopify"], check: "Each order against Shopify's own, every morning", rows: ["shopify"] },
    { from: ["AutoCount", "SiteGiant"], check: "The orders must add up to the items, for each day and channel", rows: ["orders", "units"] },
    { from: ["AutoCount"], check: "The cost of a final month against AutoCount's cost now, every night", rows: ["cost", "margin"] },
    { from: ["AutoCount"], check: "Every stock movement added up against AutoCount's balance, every hour", rows: ["stock", "days"] },
    { from: ["AutoCount"], check: "Compared with nothing", rows: ["po", "suggest"] },
    { from: ["AutoCount"], check: "Every vendor, item and month must add up, every night", rows: ["consign"] },
    { from: ["Old AutoCount book"], check: "Every month and year against the old reports' own totals", rows: ["old"] },
    { from: ["Monthly cost file", "Platforms' monthly files", "Our own targets"], check: "Compared with nothing", rows: ["marketing", "targets"] }
  ];
  var ALL_SALES = ["shops", "market", "shopify"];
  var VIEWS = {
    home: ALL_SALES.concat("fees", "cost", "margin", "stock", "orders"), report: ["market", "fees", "cost", "margin", "marketing", "targets"],
    "sales summary": ALL_SALES.concat("fees", "cost", "margin"), "sales targets": ["targets"].concat(ALL_SALES), "sales trend": ALL_SALES.concat("fees", "cost", "margin"),
    "sales top": ALL_SALES.concat("units", "cost", "margin", "stock", "po"), "sales items": ALL_SALES.concat("units", "fees", "cost", "margin"), "sales net": ["market", "payout", "export", "orders"],
    "sales orders": ["orders", "market", "shopify", "shops", "fees", "cost"], "sales stores": ["shops", "shopify", "units", "cost", "margin"], "sales issues": ["market", "shopify", "cost"], "sales history": ["old", "shops"],
    "buying speed": ["days", "units", "stock", "po"], "buying seasons": ["units", "old"], "buying stock": ["stock", "days", "po"], "buying forecast": ["suggest", "days", "units", "stock", "po", "old"], consign: ["consign"]
  };
  var PAGES = { home: "Home", report: "Marketplace report", sales: "Sales & margin", buying: "Buying", consign: "Consignment" };
  var BY_ID = {};
  FIGURES.forEach(function (f) { BY_ID[f.id] = f; });

  function state(level, word, now) { return { level: level, word: word, now: now }; }
  /* How the files behind a row stand: null when each is in and on time, else the state to show. A file that nobody waits for has no
   * entry: it is still loading, or it is not switched on. */
  function trouble(p, keys, loads) {
    var bad = null;
    keys.forEach(function (k) {
      if (bad) return;
      var f = p.files.filter(function (x) { return x.key === k; })[0];
      if (!f) bad = p.loads[loads] === "loading" ? state("idle", "Loading", "The file is still loading.") : state("idle", "Not there yet", "The file is not made yet.");
      else if (!f.asOf) bad = state("warn", "Not in", "The file \"" + f.name + "\" is not there or could not be used.");
      else if (Date.parse(p.now) - Date.parse(f.asOf) > f.staleAfterMinutes * 60000) bad = state("warn", "Late", "The newest figures are of " + (f.when ? day(sgt(f.asOf)) : time(f.asOf)) + ".");
    });
    return bad;
  }
  function asOf(p, key) { return "As of " + time(p.files.filter(function (x) { return x.key === key; })[0].asOf) + "."; }
  // A file that loads behind Home and checks itself.
  function behind(p, key, words) {
    var s = p.loads[key];
    return s === "in" ? state("ok", "Adds up", words) : s === "loading" ? state("idle", "Loading", "The file is still loading.") : state("warn", "Not in", "The file is not there or could not be used.");
  }
  function marketState(p) {
    var sg = p.sg, old = sg.on && trouble(p, ["weekly"]);
    if (!sg.on) return state("warn", "Not compared", sg.why === "loading" ? "SiteGiant's weekly file is still loading, so these are AutoCount's figures." : (sg.why === "absent" ? "SiteGiant's weekly file does not have the orders yet" : sg.why === "missing" ? "SiteGiant's weekly file is not there" : "SiteGiant's weekly file could not be read or does not add up") + ", so these are AutoCount's figures.");
    var all = sg.months.reduce(function (n, m) { return n + m.orders; }, 0), open = sg.months.reduce(function (n, m) { return n + m.open; }, 0), done = sg.months.filter(function (m) { return m.confirmed; }).length;
    var now = "Read on " + day(sg.readOn) + ". " + (open ? open.toLocaleString("en-SG") + " of " + count(all, "order", "orders") + (open === 1 ? " is" : " are") + " still open. " : "") +
      (p.shopeeTo ? "Shopee is checked against its own files up to " + day(p.shopeeTo) + "." : "Shopee is not checked against its own files yet.") + (sg.warning ? " " + sg.warning : "");
    return old ? state("warn", "Late", now) : done === sg.months.length ? state("ok", "Confirmed", now) : done ? state("info", "Partly confirmed", now) : state("info", "Still open", now);
  }
  function steps(got) {
    return !got ? state("warn", "Not in", "SiteGiant's weekly file could not be loaded.") : got.data ? state("ok", "Adds up", "The steps lead to our net sales.") : state(got.line ? "warn" : "idle", got.line ? "Not in" : "Not there yet", got.line || "The weekly file does not have these steps yet.");
  }
  function marketingState(p) {
    if (!p.costs) return state("idle", "Not set up", "The Hub has no marketing costs yet.");
    if (p.costs.waiting) return state("warn", "Not in", p.costs.waiting);
    var from = [], final = [], part = [];
    Object.keys(p.costs.months).sort().forEach(function (ym) {
      var parts = Object.keys(p.costs.months[ym]).reduce(function (l, c) { return l.concat(p.costs.months[ym][c]); }, []);
      parts.forEach(function (x) { if (x.from && from.indexOf(x.from) < 0) from.push(x.from); });
      (parts.every(function (x) { return x.final; }) ? final : part).push(HM.monthLabel(ym));
    });
    return state("idle", "Not compared", !from.length ? "No month is in yet." : ["From " + and(from) + "."].concat(final.length ? "Final: " + and(final) + "." : [], part.length ? "Not final yet: " + and(part) + "." : []).join(" "));
  }
  var ORDER = ["ok", "info", "idle", "warn"];
  // A figure made of others is as good as the weakest of them.
  function madeOf(s, ids, word) {
    var worst = ids.reduce(function (w, i) { return ORDER.indexOf(s[i].level) > ORDER.indexOf(w.level) ? s[i] : w; }, s[ids[0]]), not = ids.filter(function (i) { return s[i].level !== "ok"; });
    return not.length ? state(worst.level, worst.word, "Because of: " + and(not.map(function (i) { return BY_ID[i].name; })) + ".") : state("ok", word, "All of it: " + and(ids.map(function (i) { return BY_ID[i].name; })) + ".");
  }
  function states(p) {
    var s = {}, night = trouble(p, ["feed", "itemDays"]), moved = p.feed.months.filter(function (m) { return m.costMoved; }).map(function (m) { return m.label; });
    s.shops = night || state("ok", "Adds up", asOf(p, "feed"));
    s.market = marketState(p);
    s.fees = p.sg.on ? state(s.market.level, s.market.word, "As the sales on Shopee and Lazada.") : state("warn", "Not compared", "These are AutoCount's fees.");
    s.payout = p.loads.netSales === "loading" ? state("idle", "Loading", "The file is still loading.") : steps(p.payments);
    s.export = p.loads.netSales === "loading" ? state("idle", "Loading", "The file is still loading.") : steps(p.exports);
    var line = HS.says(p.shopify, function () { return true; }).line;
    s.shopify = p.shopify.on ? trouble(p, ["shopify"]) || state("ok", "Checked", line) : state("warn", "Not compared", line);
    s.orders = trouble(p, ["orders"], "orderLines") || state("ok", "Adds up", asOf(p, "orders"));
    s.units = madeOf(s, ALL_SALES, "Adds up");
    s.cost = night || (moved.length ? state("warn", "Moved", "The cost of " + and(moved) + " changed after the month was final.") : state("ok", "Unchanged", "No final month's cost has moved."));
    s.margin = madeOf(s, ALL_SALES.concat("fees", "cost"), "Adds up");
    s.stock = trouble(p, ["index"]) || state("ok", "Adds up", asOf(p, "index"));
    s.days = trouble(p, ["state"], "state") || state("ok", "Adds up", asOf(p, "state"));
    s.po = trouble(p, ["purchasing"], "purchasing") || state("idle", "Not compared", asOf(p, "purchasing"));
    s.suggest = state("idle", "A suggestion", "Worked out again each time the Hub opens.");
    s.consign = trouble(p, ["consignment"], "consignment") || state("ok", "Adds up", asOf(p, "consignment"));
    s.old = behind(p, "ac1Money", "Added up again when the Hub opened.");
    s.marketing = marketingState(p);
    s.targets = p.loads.targets === "in" ? state("idle", "Not compared", "Read when the Hub opened.") : p.loads.targets === "loading" ? state("idle", "Loading", "The targets are still loading.") : state("warn", "Not in", "The targets are not there or could not be loaded.");
    return s;
  }

  function lastDay(ym) { return HM.dayNum(new Date(Date.UTC(+ym.slice(0, 4), +ym.slice(5), 0)).toISOString().slice(0, 10)); }
  function months(p) {
    var NOT = { level: "idle", word: "Not compared" }, sh = p.shopify;
    function market(ym, platform) {
      var m = p.sg.on && p.sg.months.filter(function (x) { return x.month === ym && x.platform === platform; })[0];
      return !m ? NOT : m.confirmed ? { level: "ok", word: "Confirmed" } : m.open ? { level: "info", word: m.open.toLocaleString("en-SG") + " of " + count(m.orders, "order", "orders") + " open" } : { level: "info", word: "Not confirmed yet" };
    }
    function shopify(ym) {
      if (!sh.on || HM.dayNum(ym + "-01") > sh.last) return NOT;
      var left = sh.left.filter(function (o) { return o.lines.some(function (l) { return HM.dayIso(l.day).slice(0, 7) === ym; }); }).length;
      if (left) return { level: "info", word: count(left, "order", "orders") + " not compared" };
      return lastDay(ym) <= sh.last ? { level: "ok", word: "Checked" } : { level: "info", word: "Checked to " + day(HM.dayIso(sh.last)).replace(/ \d{4}$/, "") };
    }
    return { columns: [{ id: "shops", name: SHOPS }].concat(MARKET.map(function (m) { return { id: "market", name: m }; }), { id: "shopify", name: "Shopify" }),
      rows: p.feed.months.slice().sort(function (a, b) { return a.month < b.month ? 1 : -1; }).slice(0, SHOWN).map(function (m) {
        return { month: m.month, label: m.label, cells: [{ level: "ok", word: "Adds up" }].concat(MARKET.map(function (x) { return market(m.month, x); }), shopify(m.month)) };
      }) };
  }

  function pill(s) { return '<span class="pill ' + s.level + '">' + esc(s.word) + "</span>"; }
  function link(id) { return '<a href="#how-' + id + '" data-how="' + id + '">' + esc(BY_ID[id].name) + "</a>"; }
  function linksHtml(view) {
    var ids = VIEWS[view];
    return ids ? '<nav class="sr-links" aria-label="Where the figures on this page come from"><strong>Where these figures come from</strong><ul>' + ids.map(function (i) { return "<li>" + link(i) + "</li>"; }).join("") + "</ul></nav>" : "";
  }
  function pagesOf(ids) {
    var out = [];
    Object.keys(VIEWS).forEach(function (v) { var name = PAGES[v.split(" ")[0]]; if (VIEWS[v].some(function (i) { return ids.indexOf(i) >= 0; }) && out.indexOf(name) < 0) out.push(name); });
    return out;
  }
  function html(p, opts) {
    opts = opts || {};
    var s = states(p), m = months(p), head = function (words) { return '<span class="sr-label">' + words + "</span>"; }, fact = function (name, words) { return "<div><dt>" + name + "</dt><dd>" + esc(words) + "</dd></div>"; };
    return '<section class="panel" aria-labelledby="hHow">' + (opts.back ? '<p><button type="button" data-how-back>Back to ' + esc(opts.back) + "</button></p>" : "") + '<h2 id="hHow">Where the figures come from, and how they are checked</h2>' +
      '<p class="say">Each line starts at the system, goes through the check, and ends where the figure is shown. Press a figure for its row. How things stand is worked out from the files this page has just read.</p>' +
      '<div class="sr-map"><div class="sr-heads" aria-hidden="true"><b>Comes from</b><i></i><b>Checked against</b><i></i><b>Shown on</b></div><ul>' + LANES.map(function (l) {
        return '<li class="sr-lane"><div class="sr-from">' + head("Comes from") + l.from.map(function (x) { return "<b>" + esc(x) + "</b>"; }).join("") + '</div><i class="sr-go" aria-hidden="true"></i><div class="sr-check ' + s[l.rows[0]].level + '">' + head("Checked against") + "<span>" + esc(l.check) + "</span>" + pill(s[l.rows[0]]) +
          '</div><i class="sr-go" aria-hidden="true"></i><div class="sr-to">' + head("Shown on") + '<span class="sr-rows">' + l.rows.map(link).join("") + "</span><small>" + esc(pagesOf(l.rows).join(", ")) + "</small></div></li>";
      }).join("") + "</ul></div>" +
      '<p class="note">"Adds up" means that no line was lost or changed on the way from the system to this page. It cannot tell whether the line was keyed right in the first place.</p></section>' +
      '<section class="panel" aria-labelledby="hHowMonths"><h3 id="hHowMonths">Compared so far, by month</h3><table class="sr-months" data-dressed data-noexport><thead><tr><th scope="col">Month</th>' + m.columns.map(function (c) { return '<th scope="col">' + esc(c.name) + "</th>"; }).join("") + "</tr></thead><tbody>" + m.rows.map(function (r) {
        return '<tr><th scope="row">' + esc(r.label) + "</th>" + r.cells.map(function (c, i) { return '<td data-label="' + esc(m.columns[i].name) + '">' + pill(c) + "</td>"; }).join("") + "</tr>";
      }).join("") + "</tbody></table>" +
      '<p class="note">Stores, wholesale and Metro are compared with AutoCount\'s own lines only. "Not compared" is AutoCount\'s figure as it is.</p></section>' +
      '<section class="panel" aria-labelledby="hHowRows"><h3 id="hHowRows">Figure by figure</h3><div class="sr-figures">' + FIGURES.map(function (f) {
        return '<article id="how-' + f.id + '" tabindex="-1"' + (opts.pick === f.id ? ' aria-current="true"' : "") + '><header><h4>' + esc(f.name) + "</h4><p>" + esc(f.what) + "</p>" + pill(s[f.id]) + '<p class="sr-now"><b>Now:</b> ' + esc(s[f.id].now) + "</p></header><details" + (opts.phone && opts.pick !== f.id ? "" : " open") + "><summary>Source and checks</summary><dl>" +
          "<div>" + fact("Comes from", f.from) + fact("GST", f.gst) + fact("How old it can be", f.age) + "</div><div>" + fact("Compared with", f.against) + "</div><div>" + fact("Not proven yet", f.open) + fact("If the check fails", f.fails) + "</div></dl>" +
          (f.names.length ? '<p class="sr-names">On the pages: ' + esc(f.names.join(", ")) + "</p>" : "") + "</details></article>";
      }).join("") + "</div></section>";
  }
  return { FIGURES: FIGURES, LANES: LANES, VIEWS: VIEWS, states: states, months: months, html: html, linksHtml: linksHtml };
});
