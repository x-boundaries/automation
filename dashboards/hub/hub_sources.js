/* XB Performance Hub: where each figure comes from, and how it is checked (#292 row 217, INT-AUT292-051 and -054).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_metrics.js, hub_shopify.js, hub_fees.js and hub_agree.js. The page draws it
 * as #how, and every page leads to its own rows there (#how-<row id>).
 *
 * FIGURES  one row per figure: { id, name, names: its titles on the pages, what, from, gst, age, against: what it is compared with,
 *          open: what is not proven, fails: what a reader sees when the check fails or has not run }. These words say how the code
 *          works, so they change with it. How things stand today is never in them.
 * BEHIND   the one list of the files and figures behind each figure. states() reads it, so a file that gets into a figure needs its place there only.
 * LANES    the picture: the systems, the check and the rows it holds. VIEWS: the rows that each page leads to.
 * states(p) -> { row id: { level: ok, info (some of it still open), idle (compared with nothing) or warn, word, now } }: how things
 *   stand, worked out from the files that were read. No check is called done here because somebody typed so: a state is green only when
 *   the check was made on what the pages show, and a figure is as weak as the weakest file and figure in BEHIND (asWeak). A final month is
 *   not read again, so it says how many invoices and credit notes changed in it since; no count has a till receipt or a deleted document.
 * months(p) -> { columns: [{ id, name }], rows: [{ month, label, cells: [{ level, word }] }] }: what is compared so far, newest month first.
 * html(p, { pick, back, phone }) -> the page; pick = the row the reader came for; back = the name of the page they came from, for its button;
 *   phone: each row then shows its name and state, and the rest at a press, but for the picked one. linksHtml(view) -> the line under a page that leads here.
 *
 * p = { now: the time, with its offset; files: XBHubHome.files(), with their keys; sg: XBHubMarketplace.shared(); shopify: XBHubShopify.read();
 *   feed, market: XBHubFigures' feed and raw; shopeeTo: from the weekly file; payments, exports: { data, line }, or null without that file; costs: as the
 *   Marketplace report takes them, or null when they are not set up; loads: { file key: "in", "loading" or "failed" } }.
 * Pure: no DOM, no network, no clock. Pairs with hub_sources.css. Tests: tests/test_hub_sources.py.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports;
  var api = node ? factory(require("./hub_metrics.js"), require("./hub_shopify.js"), require("./hub_fees.js"), require("./hub_agree.js")) : factory(root.XBHubMetrics, root.XBHubShopify, root.XBHubFees, root.XBHubAgree);
  if (node) module.exports = api;
  else root.XBHubSources = api;
})(typeof self !== "undefined" ? self : this, function (HM, HS, FE, HA) {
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
    { id: "shops", name: "Sales in the stores, wholesale and Metro", names: SALES.concat("Number of sales", "Average basket"),
      what: "What customers paid for the goods, after discounts and returns.", from: "AutoCount: receipts, invoices and credit notes. The number of sales counts AutoCount's receipts and invoices, for Shopify too.", gst: NO_GST, age: "New every night. " + late("nightly"),
      against: "AutoCount's own lines, every night: each month and channel must add up to them, to the cent. A final month is compared with AutoCount as it was when it was last read. It is not read again: the invoices and credit notes that change in it later are counted every night.",
      open: "What changed in a final month since it was last read is not in the figures, and a changed till receipt or a deleted document is not in the count. Nothing is compared with the card machines, the cash count or the bank, nor is the number of sales, so a sale keyed wrongly in AutoCount is wrong here too.",
      fails: LATE_LINE + " If the files do not fit each other when the Hub opens, it shows no figure at all and says so." },
    { id: "market", name: "Sales on Shopee and Lazada", names: SALES.concat("When Confirmed", "Changed since", "Gross sale", "Voucher share", "Number of sales", "Average basket"),
      what: "What buyers paid for the goods, and what the platform pays for its own vouchers, after our discounts and returns.",
      from: "SiteGiant: its payment reports and its return list, order by order. A month that SiteGiant does not have comes from Shopee's income file and Lazada's income report. AutoCount for orders without a payout yet, and for a month that none of these has. The number of sales counts orders with goods sold.", gst: "Without GST. SiteGiant's amounts have it, so it comes off here.",
      age: "New once a week. " + late("weekly"),
      against: "AutoCount, order by order: an order with a difference stays open until its reason is known. An order is Confirmed once it is paid out, its return days are over, no return is open, and AutoCount agrees or the reason is known. Shopee also against Shopee's own income and balance files.",
      open: "Lazada is not compared with Lazada's own report. AutoCount's figures of a month and of new orders are compared with nothing, and can read too high until their returns are in.",
      fails: "Shopee and Lazada show AutoCount's figures on every page, and a line there says so, with a reference when the file did not add up." },
    { id: "fees", name: "Shopee and Lazada fees", names: Object.keys(FE.KINDS).map(function (k) { return FE.KINDS[k].name; }).concat("All fees", "Fee share", "Late fee share", "Platform fees", "Total expenses (net)", "Expenses as % of sales"),
      what: "What the platforms take off each order. Other channels have no fees on the Hub.", from: "SiteGiant's payment reports, or the platform's own file, for a month that SiteGiant does not have. AutoCount for orders without a payout yet.", gst: NO_GST, age: "New once a week, with the sales. " + late("weekly"),
      against: "The payout in the same report: the sale of each order, less its fees, must lead to it. Where the two differ, the order says why, such as a refund after the payout.",
      open: "The fees on a refund after the payout are our own working: we take off the same part of the percentage fees. Which item of an order an affiliate commission, a shipping cost or a correction belongs to is our own estimate. AutoCount's fees are compared with nothing.",
      fails: "The fees are AutoCount's, under AutoCount's own names, and the page says so." },
    { id: "payout", name: "Payout against our net sales", names: [],
      what: "Whether what Shopee and Lazada pay us leads to our net sales and margin. Checks, Data issues, names what does not.", from: "SiteGiant's payment reports. The cost is AutoCount's, and so are the sales and fees of orders without a payout and of orders that only AutoCount has.", gst: "The payout and its fees have GST. It comes off on the way to our net sales.", age: "New once a week. " + late("weekly") + " What is AutoCount's is new every night. " + late("nightly"),
      against: "The month's net sales, and Home's sales, cost, fees and profit: the steps must lead to them, to the cent. Each step with GST is the sum of its orders. The GST is what is left.", open: "A fee that differs without a known reason is named with its order. A month that the reports do not have is not compared.",
      fails: "Data issues says for which month and platform, and names the orders. A report that does not add up is not used at all, and a line gives the reference. No figure of the Hub changes." },
    { id: "export", name: "Order export against our net sales", names: ["Difference"],
      what: "Whether the total of SiteGiant's order export leads to our net sales. Checks, Data issues, names what does not.", from: "SiteGiant's order export, return list and payment reports.", gst: "The export has GST. It comes off at the end.", age: "New once a week. " + late("weekly"),
      against: "The month's net sales: the steps must lead to them, to the cent. Each step with GST is the sum of its orders. The GST is what is left.", open: "What no file explains is named with its order. A month without an order export starts from the payment report.", fails: "Data issues says for which month and platform, and names the orders. No figure of the Hub changes." },
    { id: "shopify", name: "Sales on Shopify", names: SALES.concat("Shopify difference", "To add", "Amount"),
      what: "What customers paid in the web shop for the goods, after discounts and returns, without shipping.", from: "AutoCount, put right with what differs from Shopify's own orders.", gst: NO_GST, age: "New every night, and checked every morning. " + late("nightly"),
      against: "Shopify's own orders, one by one, every morning. An order that is less than 10 cents off is left as rounding, at most S$1.00 in a month.",
      open: "An order that AutoCount changed after the check keeps AutoCount's figures until the next one. Shopify's payment fees are in no figure of the Hub.", fails: "The sales are AutoCount's, and a line on the page says why. A check more than " + HS.OLDEST_DAYS + " days old is not used." },
    { id: "units", name: "Units sold", names: ["Units", "Qty", "Units sold", "Units without free gifts", "Units before", "Qty vs prev"],
      what: "Pieces sold, after returns. The Buying pages leave free gifts out, and every sale without a known item, so their units can be lower than those of Top sellers.", from: "AutoCount. What came back on Shopee and Lazada is SiteGiant's return list, or the platform's own file, for a month that SiteGiant does not have, and Shopify is put right with Shopify's own orders.", gst: UNITS, age: "As the sales of the channel.",
      against: "The orders: outside Shopee and Lazada they must have the same units for each day, channel and item. It is as good as the sales and the orders.", open: "Not compared with what the shops and the warehouse handed out.", fails: "As for the sales of the channel." },
    { id: "orders", name: "Orders", names: ["Orders", "Still open", "Waiting for", "Status"],
      what: "The orders behind the figures, and whether an order can still change.", from: "SiteGiant for Shopee and Lazada, or the platform's own file, for a month that SiteGiant does not have. AutoCount for every other channel.", gst: "Without GST. On an order's card, the lines of SiteGiant or of the platform's own file are with GST and say so.", age: "As the sales of the channel.",
      against: "The items: outside Shopee and Lazada, the orders of each day, channel and item must add up to them, to the cent. On Shopee and Lazada the items are made from the orders. A final month is compared as it was last read.", open: "On Shopee and Lazada they are only as good as the sales there. A Shopify order that changed in AutoCount after the morning's check keeps AutoCount's figure until the next one.",
      fails: "Order lookup says that the orders could not be loaded. The sales on the other pages stay." },
    { id: "cost", name: "Cost", names: ["Cost"],
      what: "What the goods that were sold cost us.", from: "AutoCount's stock cost. Where a receipt from an overseas supplier was booked too low, the missing part is added.", gst: NO_GST, age: "New every night, and on Shopee and Lazada once a week with the sales. " + late("nightly"),
      against: "The cost AutoCount has now, every night, for each document of a final month: to the cent. A document with goods from overseas suppliers may be off by a cent for each such line, two at least. The other months are read again every night.", open: "The purchase prices keyed into AutoCount are not compared with the suppliers' invoices here. A small part of what is added for overseas suppliers is an estimate.",
      fails: "The month keeps its figures; only Shopee and Lazada take the new cost, with the next weekly file. Data issues, and the notes under the margins, name the month and by how much its cost moved." },
    { id: "margin", name: "Profit and margin", names: ["Profit", "Margin", "Margin %", "Net margin", "Margin before fees", "Net profit", "Profit before fees", "Profit after fees", "Margin after fees", "After fees %", "Margin before fees vs prev", "AutoCount margin"],
      what: "What is left of the sales after the cost, and after the fees.", from: "Worked out here: sales, less cost, less fees.", gst: NO_GST, age: "As the sales, the cost and the fees.",
      against: "Nothing of its own. It is as good as the sales, the cost and the fees it is made of.", open: "Ads, campaign packages and Lazada's programme fee come off in the Marketplace report only. Card fees, rent and staff come off nowhere.",
      fails: "An item without a cost shows \"No cost\" and no margin, never 0. The lines on the sales and the fees count here too." },
    { id: "stock", name: "Stock now", names: ["Stock now", "Weeks of cover", "Weeks left", "Items"],
      what: "Units on hand, and how long they last.", from: "AutoCount's stock movements.", gst: UNITS, age: "New every hour. " + late("hourly") + " Buying shows last night's close.",
      against: "AutoCount's own balance: every movement added up, for every item and place, at each run. One difference, and the run is not used.", open: "Not compared with a count on the shelf. Goods that nobody has keyed in or out yet are not in it. How long the stock lasts is our own estimate, from past sales, so it is only as new as those.",
      fails: "The last good stock stays, and Home says that the file is late." },
    { id: "days", name: "Days in stock and speed", names: ["Days in stock", "Days without stock", "Sold out on", "Sold per day", "Sell-through", "Sales missed", "Of which negative"],
      what: "On which days an item was there to sell, and how fast it sold on them.", from: "The days are from AutoCount's stock movements, the units sold are those of Units sold without free gifts. Which stock corrections count is weighed against AutoCount's own sales.", gst: UNITS, age: "New every night. " + late("nightly"),
      against: "The same movements as Stock now, which must add up to AutoCount's balance. The speed is as good as the nightly sales.", open: "Sales missed is our estimate of what more could have sold. Goods that came back and are not in AutoCount's stock are neither sold nor in stock; Sell-through says how many.", fails: "The Buying page that needs it shows no figure and says why." },
    { id: "po", name: "On order", names: ["On order", "Open PO", "PO ordered", "PO received", "PO open"],
      what: "Units on purchase orders, and what has not arrived.", from: "AutoCount's purchase orders and goods received.", gst: UNITS, age: "New every night. " + late("nightly"),
      against: "Nothing. What is open is worked out from the lines of each order.", open: "An order that will never arrive counts as on order until it is closed in AutoCount.", fails: "What is on order is not shown, and a line says that the purchase orders could not be loaded." },
    { id: "suggest", name: "Order suggestion", names: ["Suggestion: order", "Suggestion: split", "Suggestion: share", "Suggestion: target demand", "Base season, full", "Base, full season", "Sold in base (actual)", "In stock 1 to 30 days"],
      what: "How many units to order for a coming season. The buyer decides.", from: "Worked out here from past sales after returns and without free gifts, days in stock, stock now and what is on order.", gst: UNITS, age: "As those figures.",
      against: "Nothing yet: it looks ahead. Later weeks have to prove it.", open: "All of it is an estimate.", fails: "There is no suggestion, and the page says which figures are missing." },
    { id: "consign", name: "Consignment units", names: ["Sold", "Returns", "Stock issues", "Late units", "Total"],
      what: "How many units of each vendor's items moved in a month.", from: "AutoCount: sales, returns and stock issues.", gst: UNITS, age: "New every night. A month that is final does not change: what is keyed for it later shows as late units in the next one. " + late("nightly"),
      against: "Its own totals: every vendor, item and month must add up. The file of a final month must be the one that was made then.", open: "Not compared with the vendors' own counts. Items without one clear vendor stand apart, under items to fix.", fails: "The month is not shown, and the page says so." },
    { id: "old", name: "Sales before August 2026", names: ["Sales", "Units", "Share", "Same month a year before", "Change"],
      what: "Old AutoCount, all sales in the report: sales and units of each month and year, and sales of each brand.", from: "The reports of the old AutoCount, February 2023 to July 2026.", gst: NO_GST, age: "Read once. The old AutoCount does not change.",
      against: "The reports' own totals: to 1 cent when the file was made, and each month and year again whenever the Hub opens it, to the cent.", open: "The old AutoCount cannot tell shops and channels apart, so no shop, no channel and no margin is shown. Not compared with anything outside it.", fails: "Before August 2026, on Summary, shows no figure and says why." },
    { id: "marketing", name: "Marketing costs", names: ["Shopee ads", "Shopee campaign packages", "Lazada's programme fee", "Marketing costs together", "Profit after fees and marketing", "Margin after fees and marketing"],
      what: "What we spend on ads and campaigns on Shopee and Lazada.", from: FE.COST_FILE.name.charAt(0).toUpperCase() + FE.COST_FILE.name.slice(1) + ", or the platform's own monthly file. Each cost names its own. They are kept in a Google Sheet.", gst: NO_GST, age: "New once a month, typed in by hand.",
      against: "Nothing here. The person who adds a month compares it with the file.", open: "A figure that is not final says up to which day it goes, and why. Vouchers that we repay to the platforms are in no figure.", fails: "One row that is not right stops all of them: the report shows no marketing cost and names the row." },
    { id: "targets", name: "Sales targets", names: [],
      what: "What we want to sell each month on each channel.", from: "Typed on the Sales targets tab, and kept in a Google Sheet.", gst: NO_GST, age: "Read when the Hub opens.",
      against: "Nothing: a target is a decision, not a count.", open: "The sales beside a target are the ones above, with the same checks.", fails: "The tab says that the targets could not be loaded, and shows none." }
  ];
  var LANES = [
    { from: ["AutoCount"], check: "Every month and channel added up every night, to the cent; a final month as it was last read", rows: ["shops"] },
    { from: ["SiteGiant", "AutoCount", "Shopee's and Lazada's own files"], check: "Each order against AutoCount and its payout, and Shopee against its own files", rows: ["market", "fees", "payout", "export"] },
    { from: ["AutoCount", "Shopify"], check: "Each order against Shopify's own, every morning", rows: ["shopify"] },
    { from: ["AutoCount", "SiteGiant"], check: "The orders must add up to the items, for each day and channel; a final month as it was last read", rows: ["orders", "units"] },
    { from: ["AutoCount"], check: "The cost of a final month against AutoCount's cost now, every night", rows: ["cost", "margin"] },
    { from: ["AutoCount"], check: "Every stock movement added up against AutoCount's balance, every hour", rows: ["stock"] },
    { from: ["AutoCount", "SiteGiant", "Shopify"], check: "The days as Stock now, the units sold as the sales", rows: ["days"] },
    { from: ["AutoCount", "SiteGiant", "Shopify"], check: "Compared with nothing: it looks ahead", rows: ["suggest"] },
    { from: ["AutoCount"], check: "Compared with nothing", rows: ["po"] },
    { from: ["AutoCount"], check: "Every vendor, item and month must add up, every night", rows: ["consign"] },
    { from: ["Old AutoCount"], check: "Every month and year against the old reports' own totals", rows: ["old"] },
    { from: ["Monthly cost file", "Platforms' monthly files", "Our own targets"], check: "Compared with nothing", rows: ["marketing", "targets"] }
  ];
  var ALL_SALES = ["shops", "market", "shopify"];
  /* What is behind each figure. main: the file it cannot be without. files: the others that are always in it. made: the figures it is made of, with all
   * their files. inUse: files and figures (by row id) that are in it only while the Hub uses them: without them the pages show AutoCount's own figures,
   * or no stock on Buying. Not files of the night: received = SiteGiant's list of goods received back, which corrects the cost, and shopeeFiles =
   * Shopee's own files, which show what it took back after the payout: that also brings the goods back into stock and takes their cost out.
   * The weekly file says how far both go. marketing is of Shopee and Lazada only, so it has the files of their cost and not the whole row Cost,
   * which waits for the check against Shopify too; marketingState looks at a cost that moved. */
  var BEHIND = {
    shops: { main: "feed", files: ["itemDays"] },
    market: { files: ["weekly", "shopeeFiles", "feed", "itemDays"] },
    fees: { made: ["market"] },
    payout: { files: ["weekly", "received", "shopeeFiles", "feed", "itemDays"] },
    export: { files: ["weekly", "shopeeFiles"] },
    shopify: { files: ["shopify", "feed", "itemDays"] },
    units: { made: ALL_SALES.concat("orders") },
    orders: { main: "orders", made: ["market"], inUse: ["shopify"] },
    cost: { main: "feed", files: ["itemDays"], inUse: ["weekly", "received", "shopeeFiles", "shopify"] },
    margin: { made: ALL_SALES.concat("fees", "cost") },
    stock: { main: "index", files: ["itemDays"], inUse: ["weekly", "shopeeFiles", "shopify", "state"] },
    days: { main: "state", files: ["feed", "itemDays"], inUse: ["weekly", "received", "shopeeFiles", "shopify"] },
    po: { main: "purchasing" },
    suggest: { files: ["feed", "itemDays", "state", "purchasing"], inUse: ["weekly", "shopeeFiles", "shopify"] },
    consign: { main: "consignment" },
    old: { main: "ac1Money" },
    marketing: { main: "costs", files: ["received"], made: ["fees"] },
    targets: { main: "targets" }
  };
  var VIEWS = {
    home: ALL_SALES.concat("fees", "cost", "margin", "stock", "orders"), report: ["market", "fees", "cost", "margin", "marketing", "targets"],
    "sales summary": ALL_SALES.concat("fees", "cost", "margin"), "sales targets": ["targets"].concat(ALL_SALES),
    "sales top": ALL_SALES.concat("units", "cost", "margin", "stock", "po"), "sales items": ALL_SALES.concat("units", "fees", "cost", "margin"),
    "sales orders": ["orders", "market", "shopify", "shops", "fees", "cost"], "sales stores": ALL_SALES.concat("units", "cost", "margin"), "sales issues": ["market", "payout", "export", "shopify", "cost"],
    "sales compare": ALL_SALES.concat("orders"), "sales books": ["shops", "market", "fees", "cost", "margin"], "sales history": ["old"],
    "buying speed": ["days", "units", "stock", "po"], "buying seasons": ["units"], "buying stock": ["stock", "days", "po"], "buying forecast": ["suggest", "days", "units", "stock", "po"], consign: ["consign"]
  };
  var PAGES = { home: "Home", report: "Marketplace report", sales: "Sales & margin", buying: "Buying", consign: "Consignment" };
  var BY_ID = {};
  FIGURES.forEach(function (f) { BY_ID[f.id] = f; });

  function state(level, word, now) { return { level: level, word: word, now: now }; }
  /* How a file stands: null when it is in and on time, else the state to show. A file that nobody waits for has no entry: it is still
   * loading, or it is not switched on. */
  function trouble(p, key) {
    var f = p.files.filter(function (x) { return x.key === key; })[0];
    if (!f) return p.loads[key === "orders" ? "orderLines" : key] === "loading" ? state("idle", "Loading", "The file is still loading.") : state("idle", "Not there yet", "The file is not made yet.");
    if (!f.asOf || isNaN(Date.parse(f.asOf))) return state("warn", "Not in", "The file \"" + f.name + "\" is not there or could not be used.");
    return Date.parse(p.now) - Date.parse(f.asOf) > f.staleAfterMinutes * 60000 ? state("warn", "Late", "The newest figures in the file \"" + f.name + "\" are of " + (f.when ? day(sgt(f.asOf)) : time(f.asOf)) + ".") : null;
  }
  // SiteGiant's weekly file and what is in it. While it is not in use, the figures that cannot be without it say so themselves.
  var OTHER = {
    weekly: function (p) { return p.sg.on ? trouble(p, "weekly") : null; },
    received: function (p) {
      return !p.sg.on ? null : p.sg.received === null ? state("warn", "Not in", "There is no list of goods received back, so returned goods keep their cost until AutoCount has a credit note.") :
        !p.sg.received ? state("idle", "Not known", "The weekly file does not say how new the list of goods received back is.") : p.sg.warning ? state("warn", "Late", p.sg.warning) : null;
    },
    shopeeFiles: function (p) {
      var not = p.sg.on ? p.sg.months.filter(function (m) { return shopeeShort(p, m); }).map(function (m) { return m.month; }).sort() : [];
      return not.length ? state("info", SHOPEE_SHORT, "Shopee's own files do not reach the end of " + and(not.map(HM.monthLabel)) + ".") : null;
    }
  };
  var SHOPEE_SHORT = "Shopee's files missing";
  // Is this a past month that Shopee's own files do not have to its end? Lazada has no such files, the running month cannot have them yet, and a month from such a file is whole.
  function shopeeShort(p, m) { return m.platform === "Shopee" && !m.source && past(p, m.month) && !(p.shopeeTo && HM.dayNum(p.shopeeTo) >= lastDay(m.month)); }
  // Was this month over when the weekly file was made?
  function past(p, ym) { return ym < p.sg.readOn.slice(0, 7); }
  // Is it in the figures now? The weekly file and what is in it are left to OTHER.
  function inUse(p, key) { return key === "shopify" ? p.shopify.on : key !== "state" || p.files.some(function (f) { return f.key === key && f.asOf; }); }
  // All that is behind a figure, each as the state it gives, or null when it is fine.
  function parts(p, s, id) {
    var b = BEHIND[id], file = function (k) { return OTHER[k] ? OTHER[k](p) : trouble(p, k); };
    return (b.files || []).map(file).concat((b.made || []).map(function (i) { return part(s, i); }), (b.inUse || []).filter(function (k) { return inUse(p, k); }).map(function (k) { return BY_ID[k] ? part(s, k) : file(k); }));
  }
  // A figure is as weak as the weakest of what is in it: its own state stays, unless a part (a state, or null when it is fine) is weaker.
  function asWeak(own, parts) {
    var worst = parts.reduce(function (w, x) { return x && ORDER.indexOf(x.level) > ORDER.indexOf(w.level) ? x : w; }, own);
    return worst === own ? own : state(worst.level, worst.word, (own.now + " " + worst.now).trim());
  }
  // Another figure as a part. The reader finds the rest in its own row.
  function part(s, id) { return state(s[id].level, s[id].word, "The weakest part of it: " + BY_ID[id].name + "."); }
  function asOf(p, key) { return "As of " + time(p.files.filter(function (x) { return x.key === key; })[0].asOf) + "."; }
  // A file that loads behind Home and checks itself.
  function behind(p, key, words) {
    var s = p.loads[key];
    return s === "in" ? state("ok", "Adds up", words) : s === "loading" ? state("idle", "Loading", "The file is still loading.") : state("warn", "Not in", "The file is not there or could not be used.");
  }
  /* A final month is not read again: how it stands since then, or null when nothing changed in it. For one month, or for all of them. */
  function sinceFinal(months) {
    var not = months.filter(function (m) { return m.kept && m.kept.documents === null; }), more = months.filter(function (m) { return m.kept && m.kept.documents; });
    var n = more.reduce(function (t, m) { return t + m.kept.documents; }, 0);
    if (!not.length && !n) return null;
    var now = (n ? and(more.map(function (m) { return count(m.kept.documents, "invoice or credit note", "invoices and credit notes") + " of " + m.label; })) + " changed in AutoCount after the month was final, every channel together. Its figures stay as they were last read." : "") +
      (not.length ? (n ? " " : "") + "What changed in " + and(labels(not)) + " since it was final was not counted." : "");
    return not.length ? state("idle", "Changes not counted", now) : state("info", n.toLocaleString("en-SG") + " changed since final", now);
  }
  function labels(months) { return months.map(function (m) { return m.label; }); }
  function addsUp(p, key) {
    var kept = p.feed.months.filter(function (m) { return m.kept; }), old = sinceFinal(p.feed.months);
    return old ? state(old.level, old.word, asOf(p, key) + " " + old.now) : state("ok", "Adds up", asOf(p, key) + (kept.length ? " Final months: " + and(labels(kept)) + ", with no invoice or credit note changed since." : ""));
  }

  // One month of Shopee or Lazada, by the rule of the Marketplace report: Confirmed only when no order of it can change any more.
  function marketCell(p, m, platform) {
    var x = p.sg.on && p.sg.months.filter(function (y) { return y.month === m.month && y.platform === platform; })[0];
    return !x ? state("idle", "Not compared") : m.status[platform].state === "final" ? (shopeeShort(p, x) ? state("info", SHOPEE_SHORT) : state("ok", "Confirmed")) : state("info", x.open ? x.open.toLocaleString("en-SG") + " of " + count(x.orders, "order", "orders") + " open" : x.waitsFor ? "Waits for a new export" : "Not confirmed yet");
  }
  function named(platforms, of, label) { return platforms.length === of.length ? label : and(platforms) + " of " + label; }
  function soldOn(m) { return MARKET.filter(function (x) { return m.platforms[x].orders || m.platforms[x].sales; }); }
  function marketState(p) {
    var sg = p.sg;
    if (!sg.on) return state("warn", "Not compared", sg.why === "loading" ? "SiteGiant's weekly file is still loading, so these are AutoCount's figures." : (sg.why === "absent" ? "SiteGiant's weekly file does not have the orders yet" : sg.why === "missing" ? "SiteGiant's weekly file is not there" : "SiteGiant's weekly file could not be read or does not add up") + ", so these are AutoCount's figures.");
    var all = sg.months.reduce(function (n, m) { return n + m.orders; }, 0), open = sg.months.reduce(function (n, m) { return n + m.open; }, 0), done = 0, cells = 0, not = [];
    p.feed.months.forEach(function (m) {
      var sold = soldOn(m), alone = sold.filter(function (x) {
        var c = marketCell(p, m, x);
        cells++; if (c.level === "ok") done++;
        return c.level === "idle";
      });
      if (alone.length) not.push(named(alone, sold, m.label));
    });
    var own = p.feed.months.map(function (m) { return { label: m.label, files: MARKET.map(function (p) { return sg.months.filter(function (x) { return x.month === m.month && x.platform === p; }).map(function (x) { return x.source; })[0]; }).filter(Boolean) }; }).filter(function (m) { return m.files.length; });
    var now = "Read on " + day(sg.readOn) + ". " + own.map(function (m) { return m.label + " is from " + and(m.files) + ". "; }).join("") + (open ? open.toLocaleString("en-SG") + " of " + count(all, "order", "orders") + (open === 1 ? " is" : " are") + " still open. " : "") + (not.length ? "AutoCount's figures, compared with nothing: " + and(not) + ". " : "") +
      (p.shopeeTo ? "Shopee is checked against its own files up to " + day(p.shopeeTo) + "." : "Shopee is not checked against its own files yet.");
    return trouble(p, "weekly") ? state("warn", "Late", now) : done && done === cells ? state("ok", "Confirmed", now) : done ? state("info", "Partly confirmed", now) : state("info", "Still open", now);
  }
  // way: payoutWay() of the months, which finds the fees that differ without a reason.
  function feesState(p, sales, way) {
    if (!p.sg.on) return state("warn", "Not compared", "These are AutoCount's fees.");
    var off = p.sg.orders.filter(function (o) { return o.notInPayout; }), why = off.filter(function (o) { return o.note; }).length, not = off.length - why, odd = oddFees(way);
    var says = function (n, more) { return n ? " On " + count(n, "order", "orders") + " the sale less the fees is not the payout" + more : ""; };
    return asWeak(state(sales.level, sales.word, "As the sales on Shopee and Lazada." + says(why, why === 1 ? ". The order says why." : ". Each order says why.") + says(not, ", and no reason is given.") + (odd ? " " + odd : "")),
      [not || odd ? state("info", "Not all explained", "") : null]);
  }
  /* One rule for both ways: green only when every month is there, nothing is without a reason, and the steps lead to what the
   * other pages show. notes(data) -> what is wrong with the steps, one state each. */
  function steps(p, got, notes) {
    if (p.loads.netSales === "loading") return state("idle", "Loading", "The file is still loading.");
    if (!got) return state("warn", "Not in", "SiteGiant's weekly file could not be loaded.");
    if (!got.data) return got.line ? state("warn", "Not in", got.line) : state("idle", "Not there yet", "The weekly file does not have these steps yet.");
    if (!p.sg.on) return state("warn", "Not compared", "The other pages show AutoCount's figures now, and these steps do not lead to those.");
    var gone = monthsGone(p, got.data);
    if (!got.data.months.length) return state("warn", "Not in", "No month has these steps." + (gone ? " " + gone.now : ""));
    var all = notes(got.data).concat(gone).filter(Boolean), worst = asWeak(state("ok", "Adds up", ""), all);
    return state(worst.level, worst.word, ["The steps lead to our net sales."].concat(all.map(function (x) { return x.now; })).join(" "));
  }
  // Each month once, though it has a part for each platform.
  function monthsOf(parts) { return parts.map(function (m) { return m.month; }).filter(function (ym, i, a) { return a.indexOf(ym) === i; }).sort(); }
  // The past months of a platform that the reports do not have: the file names them, or AutoCount has sales there after its first month.
  function monthsGone(p, data) {
    var own = data.missing.filter(function (m) { return m.source; }), missing = data.missing.filter(function (m) { return !m.source; });      // a month from the platforms' own files is not waited for
    var all = monthsOf(data.months.concat(missing)), has = function (list, ym, x) { return list.some(function (m) { return m.month === ym && m.platform === x; }); };
    p.feed.months.forEach(function (m) { if (all.indexOf(m.month) < 0 && !own.some(function (x) { return x.month === m.month; }) && m.month > all[0] && past(p, m.month)) all.push(m.month); });
    var out = all.sort().map(function (ym) {
      var sold = p.feed.months.filter(function (m) { return m.month === ym; }).reduce(function (l, m) { return l.concat(soldOn(m)); }, []);
      var off = MARKET.filter(function (x) { return !has(data.months, ym, x) && (has(missing, ym, x) || sold.indexOf(x) >= 0); });
      return off.length ? named(off, MARKET, HM.monthLabel(ym)) : "";
    }).filter(Boolean);
    return out.length ? state("info", "Months missing", and(out) + (out.length === 1 ? " is" : " are") + " not in the reports.") : null;
  }
  // The payout of each month against Home: { ym, whys: the names of MARGIN_OFF that its platforms have, odd: has it fees without a reason }.
  function payoutWay(p) {
    var data = p.payments && p.payments.data;
    return !data || !p.sg.on ? [] : monthsOf(data.months).map(function (ym) {
      var all = HA.margin(data, { month: ym, platform: "all", sg: p.sg, market: p.market });
      return { ym: ym, whys: all.map(function (x) { return x.why; }).filter(Boolean), odd: all.some(function (x) { return x.odd.length; }) };
    });
  }
  function oddFees(way) {
    var odd = way.filter(function (m) { return m.odd; });
    return odd.length ? "A fee of " + and(odd.map(function (m) { return HM.monthLabel(m.ym); })) + " differs without a reason: Checks, Data issues, names it." : "";
  }
  function payoutNotes(p, way) {
    // A cost that moved after its month was final, or that nobody compared, is in the margin of that month here too.
    var cost = costOf(p.feed.months.filter(function (m) { return m.kept && way.some(function (w) { return w.ym === m.month; }); }));
    var on = function (why) { return and(way.filter(function (m) { return m.whys.indexOf(why) >= 0; }).map(function (m) { return HM.monthLabel(m.ym); })); }, differs = on("differs"), odd = oddFees(way);
    // Not compared is no disagreement: it has its own word, and the reason of its own months.
    var some = way.some(function (m) { return !m.whys.length; });
    return [cost, differs ? state("warn", "Does not agree", "The payout does not lead to the margin of " + differs + ": " + HA.MARGIN_OFF.differs + ".") : null].concat(["off", "sales", "month"].map(function (why) {
      return on(why) ? state(some ? "info" : "idle", some ? "Not all compared" : "Not compared", "The payout of " + on(why) + " is not compared with the other pages: " + HA.MARGIN_OFF[why] + ".") : null;
    }), odd ? state("info", "Not all explained", odd) : null);
  }
  // Data issues names the orders without a reason, and the steps that are not known of an export that is used.
  function exportNotes(data) {
    var of = function (test) { return and(monthsOf(data.months.filter(test)).map(HM.monthLabel)); };
    var off = of(function (m) { return m.steps.some(function (x) { return x.unknown && !m.why || x.step === "not_explained" && x.orders; }); }), without = of(function (m) { return m.why; });
    var unread = of(function (m) { return Object.keys(m.list).some(function (k) { return m.list[k].once === null; }); });
    return [off ? state("info", "Not all explained", "A part of " + off + " is not known or has no reason yet: Checks, Data issues, names it.") : null,
      unread ? state("info", "Not all explained", "A refund of " + unread + " on the return list cannot be read.") : null,
      without ? state("info", "Months missing", "The order export of " + without + " is not in the reports: the steps start from the payment report.") : null];
  }
  function short(n) { return day(HM.dayIso(n)).replace(/ \d{4}$/, ""); }
  // Green only when the check of this very night has every day of the sales and no order was left out.
  function shopifyState(p) {
    var sh = p.shopify, line = HS.says(sh, function () { return true; }).line;
    if (!sh.on) return state("warn", "Not compared", line);
    return trouble(p, "shopify") || (sh.left.length ? state("info", count(sh.left.length, "order", "orders") + " not compared", line) : !sh.same || sh.last < p.feed.dataTo ? state("info", "Checked to " + short(sh.last), line) :
      sh.from > p.feed.dataFrom ? state("info", "Checked from " + short(sh.from), line) : state("ok", "Checked", line));
  }
  // The cost of final months against AutoCount's cost now: null when none of them moved and all were compared.
  function costOf(kept) {
    var moved = kept.filter(function (m) { return m.costMoved; }), not = kept.filter(function (m) { return !m.kept.cost; });
    var left = not.length ? "The cost of " + and(labels(not)) + " was not compared with AutoCount's cost now." : "";
    return moved.length ? state("warn", "Moved", "The cost of " + and(labels(moved)) + " changed after the month was final." + (left ? " " + left : "")) : left ? state("idle", "Not compared", left) : null;
  }
  function costState(p) {
    var kept = p.feed.months.filter(function (m) { return m.kept; });
    return !kept.length ? state("idle", "Not compared", "No month is final yet: each is read again every night, and there is nothing to compare it with.") :
      costOf(kept) || state("ok", "Unchanged", "The cost of " + and(labels(kept)) + " is still the one in AutoCount.");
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
    return asWeak(state("idle", "Not compared", !from.length ? "No month is in yet." : ["From " + and(from) + "."].concat(final.length ? "Final: " + and(final) + "." : [], part.length ? "Not final yet: " + and(part) + "." : []).join(" ")), [costState(p)]);
  }
  var ORDER = ["ok", "info", "idle", "warn"];
  function weakest(s, ids) { return ids.reduce(function (w, i) { return ORDER.indexOf(s[i].level) > ORDER.indexOf(w.level) ? s[i] : w; }, s[ids[0]]); }
  // A figure made of others is as good as the weakest of them.
  function madeOf(s, id) {
    var ids = BEHIND[id].made, worst = weakest(s, ids), not = ids.filter(function (i) { return s[i].level !== "ok"; });
    return not.length ? state(worst.level, worst.word, "Because of: " + and(not.map(function (i) { return BY_ID[i].name; })) + ".") : state("ok", "Adds up", "All of it: " + and(ids.map(function (i) { return BY_ID[i].name; })) + ".");
  }
  // How each figure stands by itself, once its main file is in. What is behind it is in BEHIND.
  var OWN = {
    shops: function (p) { return addsUp(p, "feed"); },
    market: marketState,
    fees: function (p, s, way) { return feesState(p, s.market, way); },
    payout: function (p, s, way) { return steps(p, p.payments, function () { return payoutNotes(p, way); }); },
    export: function (p) { return steps(p, p.exports, exportNotes); },
    shopify: shopifyState,
    orders: function (p) { return addsUp(p, "orders"); },
    units: function (p, s) { return madeOf(s, "units"); },
    cost: costState,
    margin: function (p, s) { return madeOf(s, "margin"); },
    stock: function (p) { return state("ok", "Adds up", asOf(p, "index")); },
    days: function (p) { return state("ok", "Adds up", asOf(p, "state")); },
    po: function (p) { return state("idle", "Not compared", asOf(p, "purchasing")); },
    suggest: function () { return state("idle", "A suggestion", "Worked out again each time the Hub opens."); },
    consign: function (p) { return state("ok", "Adds up", asOf(p, "consignment")); },
    old: function (p) { return behind(p, "ac1Money", "Added up again when the Hub opened."); },
    marketing: marketingState,
    targets: function (p) { return p.loads.targets === "in" ? state("idle", "Not compared", "Read when the Hub opened.") : p.loads.targets === "loading" ? state("idle", "Loading", "The targets are still loading.") : state("warn", "Not in", "The targets are not there or could not be loaded."); }
  };
  var SELF = ["ac1Money", "costs", "targets"];      // these files come with their own word, and not with a time
  // A figure comes after those it is made of.
  var IN_TURN = ALL_SALES.concat("fees", "payout", "export", "orders", "units", "cost", "margin", "stock", "days", "po", "suggest", "consign", "old", "marketing", "targets");
  function states(p) {
    var s = {}, way = payoutWay(p);
    IN_TURN.forEach(function (id) {
      var main = BEHIND[id].main;
      var own = main && SELF.indexOf(main) < 0 && trouble(p, main) || OWN[id](p, s, way);
      // Without marketing costs there is no profit after them, so nothing else is in that row.
      s[id] = id === "marketing" && !p.costs ? own : asWeak(own, parts(p, s, id));
    });
    return s;
  }

  function lastDay(ym) { return HM.dayNum(new Date(Date.UTC(+ym.slice(0, 4), +ym.slice(5), 0)).toISOString().slice(0, 10)); }
  function months(p) {
    var sh = p.shopify, night = trouble(p, "feed") || trouble(p, "itemDays"), weekly = p.sg.on && trouble(p, "weekly") || night, morning = sh.on && trouble(p, "shopify") || night;
    // A cell is not green while its file is late or not in.
    function cell(c, bad) { return bad && c.level === "ok" ? { level: bad.level, word: bad.word } : { level: c.level, word: c.word }; }
    function shopify(ym) {
      var first = HM.dayNum(ym + "-01"), last = lastDay(ym);
      if (!sh.on || first > sh.last || last < sh.from) return state("idle", "Not compared");
      var left = sh.left.filter(function (o) { return o.lines.some(function (l) { return HM.dayIso(l.day).slice(0, 7) === ym; }); }).length;
      return left ? state("info", count(left, "order", "orders") + " not compared") : last > sh.last ? state("info", "Checked to " + short(sh.last)) : first < sh.from ? state("info", "Checked from " + short(sh.from)) :
        sh.same ? state("ok", "Checked") : state("info", "Checked an earlier night");
    }
    return { columns: [{ id: "shops", name: SHOPS }].concat(MARKET.map(function (m) { return { id: "market", name: m }; }), { id: "shopify", name: "Shopify" }),
      rows: p.feed.months.slice().sort(function (a, b) { return a.month < b.month ? 1 : -1; }).slice(0, SHOWN).map(function (m) {
        return { month: m.month, label: m.label, cells: [cell(sinceFinal([m]) || state("ok", "Adds up"), night)].concat(MARKET.map(function (x) { return cell(marketCell(p, m, x), weekly); }), cell(shopify(m.month), morning)) };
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
      '<div class="sr-map"><div class="sr-heads" aria-hidden="true"><b>Comes from</b><i></i><b>Checked against</b><i></i><b>Shown on, and how it stands</b></div><ul>' + LANES.map(function (l) {
        return '<li class="sr-lane"><div class="sr-from">' + head("Comes from") + l.from.map(function (x) { return "<b>" + esc(x) + "</b>"; }).join("") + '</div><i class="sr-go" aria-hidden="true"></i><div class="sr-check ' + weakest(s, l.rows).level + '">' + head("Checked against") + "<span>" + esc(l.check) + "</span>" +
          '</div><i class="sr-go" aria-hidden="true"></i><div class="sr-to">' + head("Shown on, and how it stands") + '<span class="sr-rows">' + l.rows.map(function (i) { return "<span>" + link(i) + pill(s[i]) + "</span>"; }).join("") + "</span><small>" + esc(pagesOf(l.rows).join(", ")) + "</small></div></li>";
      }).join("") + "</ul></div>" +
      '<p class="note">"Adds up" means that no line was lost or changed on the way from the system to this page. A final month is not read again: it says how many invoices and credit notes changed in AutoCount since. A changed till receipt or a deleted document is not counted. "Adds up" cannot tell whether the line was keyed right in the first place.</p></section>' +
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
  return { FIGURES: FIGURES, LANES: LANES, VIEWS: VIEWS, BEHIND: BEHIND, states: states, months: months, html: html, linksHtml: linksHtml };
});
