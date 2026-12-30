/* XB Performance Hub: what every table answers and what every column means, in plain words (#292 row 85).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, after hub_fees.js; the page passes it to XBColumns.make()
 * (dashboards/shared/xb_columns.js), which shows the words as a hint on the column title and as a list in the table's
 * "How this is worked out" box. tests/test_hub_words.py checks that every column the Hub modules draw has its words.
 * GUIDES explains a whole view: hub_notes.js draws it. byDay(view) is one line for the page to show there. Words only: no real figures, no code, no names of people.
 */
(function (root, factory) {
  "use strict";
  var node = typeof module === "object" && module.exports, api = factory(node ? require("./hub_fees.js") : root.XBHubFees);
  if (node) module.exports = api;
  else root.XBHubWords = api;
})(typeof self !== "undefined" ? self : this, function (FE) {
  "use strict";
  var NOGST = "S$ without GST, after vouchers and returns.";
  var FEE = "A minus is a cost, a plus is money back. A dash: this channel has none in AutoCount.";
  var COMMON = {
    "Brand": "The item's brand in AutoCount.",
    "Category": "The item's category in AutoCount.",
    "Item": "The item code, with its name under it.",
    "Units": "Pieces sold, after returns. Free gifts are counted too.",
    "Units without free gifts": "Pieces sold in the period, after returns. Free gifts are left out, so it can be lower than Units in Top sellers.",
    "Units, old AutoCount": "Pieces sold in the shops, as the old AutoCount has them.",
    "Qty": "Pieces sold, after returns. Free gifts are counted too.",
    "Net sale": "What the customers paid for the goods. " + NOGST,
    "Net sales": "What the customers paid for the goods. " + NOGST,
    "Sales": "What the customers paid for the goods. " + NOGST,
    "Price": "The price of the units sold, before discounts and returns.",
    "Returns": "What went back to customers for returned units.",
    "Discounts": "Bundles, vouchers and other discounts on these units.",
    "Shopify difference": "What to add to AutoCount's sale to get Shopify's own, for example a refund that AutoCount took off twice.",
    "Cost": "AutoCount's stock cost of the units sold.",
    "All fees": "The Shopee or Lazada fees together. A minus is a cost, a plus is money back. Other channels have no fees in AutoCount.",
    "Profit": "Net sale, less fees, less cost. Before ads, campaign packages and Lazada's programme fee.",
    "Margin before fees": "What is left after cost, before platform fees, as a % of net sales.",
    "Platform fees": "Shopee and Lazada fees. A minus is a cost, a plus is money back.",
    "Profit after fees": "Net sale less cost and platform fees.",
    "Net profit": "Net sale less cost, before platform fees.",
    "Margin after fees": "What is left after cost and Shopee or Lazada fees, as a % of net sale. Other channels have no fees in AutoCount.",
    "After fees %": "Margin after fees as a % of net sales.",
    "Margin": "Sales less cost.",
    "Margin %": "Sales less cost, as a % of sales. Before platform fees.",
    "Share": "This row as a % of the total.",
    "Month before": "The same figure one month earlier. For a month still running, the same days.",
    "Change": "Up or down against the earlier figure, in %.",
    "Status": "Final: the month's figures are in. Confirmed: every order in it is paid out and checked. Provisional: still open. A later correction can still come.",
    "Stock now": "Units on hand at the last count in the file.",
    "Weeks of cover": "How many weeks the stock lasts at the speed it sold in this period.",
    "Qty vs prev": "Units against the same number of days just before.",
    "Sales vs prev": "Sales against the same number of days just before.",
    "Margin before fees vs prev": "Margin before fees against the same number of days just before, in points.",
    "Last 6 months": "Sales by month. Point at the line to read the figures.",
    "Platform": "Shopee or Lazada.",
    "Same month a year before": "Sales of the same month one year earlier.",
    "Orders": "Orders placed in the period.",
    "Still open": "Orders whose figure can still change.",
    "Waiting for": "What has to arrive before the order's figure is final.",
    "AutoCount margin": "Margin as AutoCount shows it, before vouchers and fees.",
    "Units before": "Pieces sold in the month before.",
    "Old book: sales": "Sales of the two stores in the old AutoCount book, before Aug 2026. S$ without GST.",
    "Old book: margin %": "Margin of the two stores in the old AutoCount book.",
    "MG and JBM stores now: net sales": "Sales of the two stores in the new AutoCount book, since Aug 2026. Never added to the old book. " + NOGST,
    "MG and JBM stores now: margin %": "Margin of the two stores in the new AutoCount book."
  };
  var CONS = {
    say: "How many units each vendor's items moved this month. No prices.",
    cols: { "Sold": "Units out on sales documents.", "Returns": "Units that came back.", "Stock issues": "Units that left on a stock issue, for example a sample or a write-off.",
      "Late units": "Units of an earlier month that were found after that month was final.", "Total": "Sold, less returns, plus stock issues and late units. This is what the vendor's file shows." }
  };
  var T = {
    groupTable: { say: "How much each channel sold, and how that compares." },
    items: { say: "What each item leaves us, step by step. Press a title to sort." },
    brandsByChannel: { say: "The same net sales, one column for each channel.", cols: { "Total": "All channels together, the same figure as Net sale above." } },
    netWay: { say: "How the platforms' payout becomes our net sales, and what is left of them. Press a line for its steps and orders.", cols: {
      "Step": "What is added or taken off. The bold lines are where the lines above them lead.", "Shopee": "Shopee's orders, by the day of the order.", "Lazada": "Lazada's orders, by the day of the order." } },
    payColumns: { say: "Every column of SiteGiant's payment report, with its total. Press one for its orders.", cols: {
      "Column in the report": "The name in SiteGiant, and what we count it as.", "Total": "The total of the column in SiteGiant's report, S$ with GST." } },
    netExport: { say: "How the total of SiteGiant's order export becomes our net sales. Press a line for its steps and orders.", cols: {
      "Step": "What is added or taken off. The bold lines are where the lines above them lead.", "Shopee": "Shopee's orders, by the day of the order.", "Lazada": "Lazada's orders, by the day of the order." } },
    "iss-shopify": { say: "Why Shopify in the Hub is not AutoCount's figure.", cols: { "Step": "A figure in bold, or what comes on or off on the way to the next one.", "Amount": "S$ without GST and shipping." } },
    "iss-shopify-orders": { say: "The orders behind it. Those to correct in AutoCount come first.", cols: { "Order": "Shopify's order number, or AutoCount's document number when it has none.", "Why": "What differs.", "To add": "S$ without GST that the Hub adds to AutoCount's sale of this month.", "In AutoCount": "Whether somebody has to correct the order there. An order that changed there since the check, or waits for a new one, is not put right in the Hub." } },
    netReturns: { say: "Why the refund column of SiteGiant's return list adds up to more than buyers got back.", cols: {
      "Refunds": "From the column's total to what was given back.", "Shopee": "Returns of the month's Shopee orders.", "Lazada": "Returns of the month's Lazada orders." } },
    netMonths: { say: "Shopee and Lazada sales of the month, from the platforms' own reports." },
    netDays: { say: "The same sales by the day of the order." },
    netOrders: { say: "The same sales, one line per order." },
    bSpeed: { say: "", cols: {
      "#": "Place in the ranking.",
      "Sold per day": "Units without free gifts for each day it was in stock. Days without stock do not count against it.",
      "Stock now": "Units on hand at last night's close, in the places the chosen channel sells from, each place counted once.",
      "On order": "Units on purchase orders that have not arrived. For the whole company.",
      "Look at": "What to check before you act on this row.",
      "Days in stock": "Days in the period with at least one unit on hand.",
      "Days without stock": "Days in the period with nothing to sell.",
      "Sold out on": "The day the stock first reached 0 and stayed there.",
      "Sales missed": "It sold out fast and stayed out, so it could have sold more.",
      "Sell-through": "Units without free gifts as a % of all the units we had (stock at go-live plus goods received). It can be under 100% with no stock left: goods that came back may not be in AutoCount's stock, which the cell says, and units also leave as free gifts, on stock issues, write-offs or sales before the sales file starts.",
      "Checks": "Reasons to read the row with care." } },
    szGrid: { say: "Units sold in each size and colour. Darker means more.", cols: { "Total": "All sizes of the colour, those not listed too." } },
    szStyles: { say: "The styles behind these units, most sold first. Press one to see its sizes and colours.", cols: { "Best size": "The size that sold most, and its share of the style.", "Best colour": "The colour that sold most, and its share of the style.", "Share": "This style as a % of all units above." } },
    szSeasons: { say: "The same items, one season per line, newest first. SS is Feb to Jul, FW is Aug to Jan.", cols: { "Total": "All units of the season, sizes or colours not listed too." } },
    bSplit: { say: "How a new order could be shared over the sizes, from past seasons.", cols: { "Suggestion: share": "Each size's part of past sales. The latest complete season counts most." } },
    bStock: { say: "What is on hand and what is still to come, by size.", cols: {
      "Stock now": "Units on hand at last night's close.", "Of which negative": "Units AutoCount shows below zero. Usually a sale booked before the goods.",
      "PO ordered": "Units on all purchase orders for the size.", "PO received": "Units of those orders that have arrived.", "PO open": "Units still to arrive.", "Items": "How many item codes are in the row." } },
    bForecast: { say: "The suggested order, size by size. The buyer decides.", cols: {
      "Suggestion: split": "Each size's part of the target demand. Every style is shared over its sizes by its own past sales.", "Base season, full": "Units of the season the suggestion starts from. Where days in stock are known, sales are added for the days without stock and for those still to come.",
      "Suggestion: target demand": "Units we expect to sell in the new season.", "Stock now": "Units on hand. Each is taken off the order of its own style, colour and size only.",
      "Open PO": "Units already ordered. Each is taken off the order of its own style, colour and size only.",
      "Suggestion: order": "What each colour of each style still needs after its own stock and open orders, added up. It can be more than target demand less stock, because extra stock of one never covers another." } },
    bStyles: { say: "The styles behind the suggestion.", cols: { "Sold in base (actual)": "Units really sold in the season it starts from. Since go-live they are after returns and without free gifts.", "Base, full season": "The same, plus sales for the days without stock and for those still to come.", "Items": "How many item codes are in the style.", "In stock 1 to 30 days": "How many of those items were in stock for 1 to 30 days in that season. Their base can still be too high. An item with no day in stock on record is not counted here.",
      "Suggestion: order": "What the colours of this style still need after their own stock and open orders, added up." } },
    consVendors: CONS, consItemTable: { say: "This vendor's items.", cols: CONS.cols },
    topList: { say: "The item codes that sold most, and whether there is stock left.", cols: {
      "#": "Place by units sold.", "Units sold": "Pieces sold in the period, after returns.", "Stock now": "Units on hand at the last hourly count. Goods in transit and defective goods are left out.",
      "On order": "Units on purchase orders that have not arrived. For the whole company.", "Weeks left": "How long the stock lasts at the period's pace." } },
    top: { say: "What sold best, and whether there is stock left. Open a row to see what is in it.", cols: { "Stock now": "Units on hand at the last hourly count. Goods in transit and defective goods are left out.",
      "Margin before fees": "What is left after cost, before platform fees, as a % of sales. n/a when sales are 0 or less. Consignment items may use another cost." } }
  };
  // The fees: what each is (hub_fees.js), and how one order's fee is shared over its items.
  var SHARED = { shipping: "We share it by piece. ", affiliate: "We share it by net sale. ", other: "We share them by net sale. ", fresh: "They are AutoCount's, shared by net sale. " };
  Object.keys(FE.KINDS).forEach(function (k) { COMMON[FE.KINDS[k].name] = FE.KINDS[k].says + " " + (SHARED[k] || "") + FEE; });
  // Titles that change with the picks: a month ("Oct 2026"), the same days of it ("1 to 21 Oct 2026"), a channel.
  function other(label, key) {
    if (/^[A-Z][a-z]{2} \d{4}$/.test(label)) return "Sales in " + label + ". " + NOGST;
    if (/^\d{1,2}( to \d{1,2})? [A-Z][a-z]{2} \d{4}$/.test(label)) return "Sales of the same days one month earlier. " + NOGST;
    if (key === "brandsByChannel") return "Net sale in " + label + ". " + NOGST;
    return "";
  }
  /* What a whole view answers and how, for its one closed box (hub_notes.js guide). Five steps at most. The example is made
   * up; tests/test_hub_brands.py works it out with the page's own rule. */
  var GUIDES = {
    itemMargin: {
      answers: "What each item leaves us after discounts, returns, platform fees and its cost.",
      steps: [["Net sale", "the item's price, less its own discounts and returns."],
        ["Fees", "SiteGiant's fees for the order. Platform commission, payment processing, and voucher and free shipping fees go to each item by its net sale, because that is what the platforms charge on."],
        ["Exact or estimate", "exact: orders with one item, and the platform commission, payment processing, and voucher and free shipping fees. Estimates: affiliate commission, corrections and small fees (by net sale), shipping (by piece), and every line of an order whose discount or returned item SiteGiant does not tell. The order card marks them \"our split\"."],
        ["Profit", "net sale, less fees, less AutoCount's cost. A returned item's cost comes out once the goods are back in stock."],
        ["Margin after fees", "profit as a % of net sale. Affiliate commission counts as a fee here."]],
      example: { title: "An example: one order with a jacket and a cap", cols: ["Jacket", "Cap", "Order"], key: ["Net sale", "Payout from SiteGiant", "Profit", "Margin after fees"],
        rows: [["Price", "218.00", "54.50", "272.50"], ["Bundle 10%, then voucher", "-61.04", "-15.26", "-76.30"], ["Net sale", "156.96", "39.24", "196.20"], ["Platform commission", "-22.24", "-5.56", "-27.80"], ["Payment processing", "-5.14", "-1.28", "-6.42"], ["Voucher and free shipping fees", "-8.55", "-2.14", "-10.69"], ["Affiliate commission", "-8.72", "-2.18", "-10.90"],
          ["Shipping we paid", "-1.15", "-1.15", "-2.30"], ["Payout from SiteGiant", "111.16", "26.93", "138.09"], ["Without GST", "101.98", "24.71", "126.69"], ["Cost", "-60.00", "-15.00", "-75.00"], ["Profit", "41.98", "9.71", "51.69"], ["Margin after fees", "29.2%", "27.0%", "28.7%"]],
        note: "The margin is a % of the net sale without GST: 144.00, 36.00 and 180.00." },
      missing: "Not in it: ads, campaign packages and Lazada's programme fee, so " + FE.COST_FILE.margin + " is lower. Lazada bills that fee apart from its orders, so it is not in the voucher and free shipping fees. Shopify's payment fees are not in it either."
    },
    payments: {
      answers: "How the payout in SiteGiant's report becomes our net sales, and what is left after fees and cost.",
      steps: [["Payout", "what Shopee and Lazada pay us for the month's orders, by the day of the order."],
        ["Sale in SiteGiant's report", "the payout, with the fees and shipping that came off added back."],
        ["What we count in another way", "orders where SiteGiant's report is behind, such as a refund after the payout. Each line has its reason and its orders."],
        ["Net sales", "the same without GST. Home, Trend and the Marketplace report have this figure, plus AutoCount's sale of orders that SiteGiant has no payout for yet."],
        ["Margin after fees", "net sales, less the fees without GST, less AutoCount's cost, as a % of net sales. It is the margin of the other pages, to the cent."]],
      example: { title: "An example: one order", cols: ["Order"], key: ["Sale in SiteGiant's report", "Net sales", "Profit after fees", "Margin after fees"],
        rows: [["Payout in SiteGiant's report", "97.01"], ["Fees and shipping", "+11.99"], ["Sale in SiteGiant's report", "109.00"], ["GST", "-9.00"], ["Net sales", "100.00"], ["Fees and shipping, without GST", "-11.00"], ["Cost of the goods", "-50.00"], ["Profit after fees", "39.00"], ["Margin after fees", "39.0%"]],
        note: "The payout is already without the fees. They are added back to find the sale, and come off again for the margin." },
      missing: "Not in it: ads, campaign and marketing packages, Lazada's programme fee and vouchers that we repay, so " + FE.COST_FILE.margin + " is lower."
    },
    exports: {
      answers: "Why the totals of the two SiteGiant exports are not our net sales, and what makes the difference.",
      steps: [["Total of the orders", "every order of the month in the order export, once. Without that export, the orders in SiteGiant's payment report."],
        ["Returns", "what buyers got back by the return list, each return once. When the platform took back more than that, it is mostly what its voucher or coins had paid."],
        ["Discounts that the platforms pay us", "the buyer paid less, and Shopee or Lazada pays us the rest. So it is our sale."],
        ["Net sales with GST", "what is left. Each order can be opened to see its own steps."],
        ["Net sales", "the same without GST. It is the month's figure on the other tabs."]],
      example: { title: "An example: four orders on Lazada", cols: ["Column, added up", "Counted once"], key: ["Total of the orders", "Net sales with GST", "Net sales"],
        rows: [["Total of the orders", "343.60", "300.00"], ["Cancelled orders", "", "-60.00"], ["Given back on the return list", "-87.20", "-43.60"], ["Lazada's part of a discount", "", "+5.00"], ["Net sales with GST", "", "201.40"], ["GST", "", "-16.63"], ["Net sales", "", "184.77"]],
        note: "The returned order had two items, so both exports have it in two rows: its total of 43.60 and its refund of 43.60 are there twice. We count each once." },
      missing: "Not in it: fees, cost and margin. They are on the tab From payout to margin."
    }
  };
  // The views that count by day or week, and the line that says which day a till sale counts on (#292 row 137).
  var BY_DAY = ["home", "sales stores", "sales top", "buying speed", "buying seasons"];
  function byDay(view) { return BY_DAY.indexOf(view) < 0 ? "" : "A till sale counts on the day it was rung up. Months follow AutoCount's date for the stores, so they match the books."; }
  return { common: COMMON, tables: T, other: other, GUIDES: GUIDES, byDay: byDay };
});
