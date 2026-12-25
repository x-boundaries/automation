/* XB Performance Hub: what every table answers and what every column means, in plain words (#292 row 85).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py; the page passes it to XBColumns.make()
 * (dashboards/shared/xb_columns.js), which shows the words as a hint on the column title and as a list in the table's
 * "How this is worked out" box. tests/test_hub_words.py checks that every column the Hub modules draw has its words.
 * Words only: no figures, no code, no names of people.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubWords = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var NOGST = "S$ without GST, after vouchers and returns.";
  var COMMON = {
    "Brand": "The item's brand in AutoCount.",
    "Item": "The item code, with its name under it.",
    "Units": "Pieces sold, after returns. Free gifts are counted too.",
    "Qty": "Pieces sold, after returns. Free gifts are counted too.",
    "Net sale": "What the customers paid for the goods. " + NOGST,
    "Net sales": "What the customers paid for the goods. " + NOGST,
    "Sales": "What the customers paid for the goods. " + NOGST,
    "Gross sale": "The price before vouchers and discounts.",
    "Voucher share": "The part of the order's vouchers that falls on this item, by sale value.",
    "Cost": "AutoCount's stock cost of the units sold.",
    "Net margin": "What is left after cost, before platform fees, as a % of net sale.",
    "Margin before fees": "What is left after cost, before platform fees, as a % of net sales.",
    "Fee share": "Shopee or Lazada fees on these sales. A minus is a cost, a plus is a rebate. Other channels have no fees in AutoCount.",
    "Platform fees": "Shopee and Lazada fees. A minus is a cost, a plus is a rebate.",
    "Profit after fees": "Net sale less cost and platform fees.",
    "Net profit": "Net sale less cost, before platform fees.",
    "Margin after fees": "What is left after cost and Shopee or Lazada fees, as a % of net sale. Other channels have no fees in AutoCount.",
    "After fees %": "Margin after fees as a % of net sales.",
    "Margin": "Sales less cost.",
    "Margin %": "Sales less cost, as a % of sales. Before platform fees.",
    "Margin after marketplace fees %": "Sales less cost and Shopee or Lazada fees, as a % of sales. Shopify's own fees are not in AutoCount.",
    "Share": "This row as a % of the total.",
    "Month before": "The same figure one month earlier. For a month still running, the same days.",
    "Change": "Up or down against the earlier figure, in %.",
    "Status": "Final: the platforms have finished sending the month. Confirmed: every order in it is paid out and checked. Provisional: still open. A later correction can still come.",
    "Stock now": "Units on hand at the last count in the file.",
    "Weeks of cover": "How many weeks the stock lasts at the speed it sold in this period.",
    "Qty vs prev": "Units against the same number of days just before.",
    "Sales vs prev": "Sales against the same number of days just before.",
    "Margin vs prev": "Margin % against the same number of days just before, in points.",
    "Last 6 months": "Sales by month. Point at the line to read the figures.",
    "Platform": "Shopee or Lazada.",
    "Same month a year before": "Sales of the same month one year earlier.",
    "Orders": "Orders placed in the period.",
    "Still open": "Orders whose figure can still change.",
    "Waiting for": "What has to arrive before the order's figure is final.",
    "AutoCount margin": "Margin as AutoCount shows it, before vouchers and fees.",
    "Units before": "Pieces sold in the month before.",
    "AC1 sales": "Sales in the old AutoCount book, before Aug 2026.",
    "AC1 margin %": "Margin in the old AutoCount book.",
    "AC2 net sales (all channels)": "Sales in the new AutoCount book, since Aug 2026. Never added to the old book.",
    "AC2 margin % before fees": "Margin in the new AutoCount book, before platform fees."
  };
  var CONS = {
    say: "How many units each vendor's items moved this month. No prices.",
    cols: { "Sold": "Units out on sales documents.", "Returns": "Units that came back.", "Stock issues": "Units that left on a stock issue, for example a sample or a write-off.",
      "Late units": "Units of an earlier month that were found after that month was final.", "Total": "Sold, less returns, plus stock issues and late units. This is what the vendor's file shows." }
  };
  var T = {
    groupTable: { say: "How much each channel sold, and how that compares." },
    items: { say: "Every item sold this month in the channel picked. Press a title to sort." },
    brandsByChannel: { say: "The same net sales, one column for each channel.", cols: { "Total": "All channels together, the same figure as Net sale above." } },
    netMonths: { say: "Shopee and Lazada sales of the month, from the platforms' own reports." },
    netDays: { say: "The same sales by the day of the order." },
    netOrders: { say: "The same sales, one line per order." },
    bSpeed: { say: "", cols: {
      "#": "Place in the ranking.",
      "Units sold": "Pieces sold in the period, after returns. Free gifts are not counted.",
      "Sold per day": "Units sold for each day it was in stock. Days without stock do not count against it.",
      "Stock now": "Units on hand at last night's close, in the places the chosen channel sells from, each place counted once.",
      "On order": "Units on purchase orders that have not arrived. For the whole company.",
      "Look at": "What to check before you act on this row.",
      "Days in stock": "Days in the period with at least one unit on hand.",
      "Days without stock": "Days in the period with nothing to sell.",
      "Sold out on": "The day the stock first reached 0 and stayed there.",
      "Sales missed": "It sold out fast and stayed out, so it could have sold more.",
      "Sell-through": "Units sold as a % of all the units we had (stock at go-live plus goods received). It can be under 100% with no stock left: units also leave on stock issues, write-offs or sales before the sales file starts.",
      "Checks": "Reasons to read the row with care." } },
    szGrid: { say: "Units sold in each size and colour. Darker means more.", cols: { "Total": "All sizes of the colour, those not listed too." } },
    szStyles: { say: "The styles behind these units, most sold first. Press one to see its sizes and colours.", cols: { "Units": "Pieces sold in the period, after returns.", "Best size": "The size that sold most, and its share of the style.", "Best colour": "The colour that sold most, and its share of the style.", "Share": "This style as a % of all units above." } },
    szSeasons: { say: "The same items, one season per line, newest first. SS is Feb to Jul, FW is Aug to Jan.", cols: { "Total": "All units of the season, sizes or colours not listed too." } },
    bSplit: { say: "How a new order could be shared over the sizes, from past seasons.", cols: { "Suggestion: share": "Each size's part of past sales. The latest complete season counts most." } },
    bStock: { say: "What is on hand and what is still to come, by size.", cols: {
      "Stock now": "Units on hand at last night's close.", "Of which negative": "Units AutoCount shows below zero. Usually a sale booked before the goods.",
      "PO ordered": "Units on all purchase orders for the size.", "PO received": "Units of those orders that have arrived.", "PO open": "Units still to arrive.", "Items": "How many item codes are in the row." } },
    bForecast: { say: "The suggested order, size by size. The buyer decides.", cols: {
      "Suggestion: split": "Each size's part of the target demand. Every style is shared over its sizes by its own past sales.", "Base season, full": "Units of the season the suggestion starts from, made up for days without stock where that is known.",
      "Suggestion: target demand": "Units we expect to sell in the new season.", "Stock now": "Units on hand. Each is taken off the order of its own style, colour and size only.",
      "Open PO": "Units already ordered. Each is taken off the order of its own style, colour and size only.",
      "Suggestion: order": "What each colour of each style still needs after its own stock and open orders, added up. It can be more than target demand less stock, because extra stock of one never covers another." } },
    bStyles: { say: "The styles behind the suggestion.", cols: { "Sold in base (actual)": "Units really sold in the season it starts from.", "Base, full season": "The same, made up for days without stock.", "Items": "How many item codes are in the style.", "Stock-out corrected": "How many of those items were made up for days without stock.",
      "Suggestion: order": "What the colours of this style still need after their own stock and open orders, added up." } },
    consVendors: CONS, consItemTable: { say: "This vendor's items.", cols: CONS.cols },
    top: { say: "What sold best, and whether there is stock left. Open a row to see its products.", cols: { "Stock now": "Units on hand at the last hourly count. Goods in transit and defective goods are left out.",
      "Margin %": "Sales less cost, as a % of sales, before platform fees. n/a when sales are 0 or less. Consignment items may use another cost." } }
  };
  // Titles that change with the picks: a month ("Oct 2026"), the same days of it ("1 to 21 Oct 2026"), a channel.
  function other(label, key) {
    if (/^[A-Z][a-z]{2} \d{4}$/.test(label)) return "Sales in " + label + ". " + NOGST;
    if (/^\d{1,2}( to \d{1,2})? [A-Z][a-z]{2} \d{4}$/.test(label)) return "Sales of the same days one month earlier. " + NOGST;
    if (key === "brandsByChannel" || key === "items") return "Net sale in " + label + ". " + NOGST;
    return "";
  }
  return { common: COMMON, tables: T, other: other };
});
