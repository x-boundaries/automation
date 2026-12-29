/* XB Performance Hub: the one name and the one plain line of every Shopee and Lazada fee (#292 row 218, INT-AUT292-055).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py, before hub_metrics.js. Every page, the chat, the email copy, the
 * PDF and the Excel file take the names from here, so a fee has one name everywhere. The word "programme" is kept for Lazada's
 * programme fee, a marketing cost (hub_marketing.js): no fee on an order has it in its name.
 *
 *   KINDS     { kind: { id, name, says } }. id = the name a line had until Dec 2026. Kept versions of the Marketplace report hold it,
 *             so it never changes: it is how an old version is compared with the figures now.
 *   line(id)  -> { name, says } of a fee line. A month without SiteGiant's figures has AutoCount's own names: they stay as they
 *             are, and the line says what such a fee is where its name tells.
 *   COST_FILE { name, margin } the file that the marketing costs come from, and its margin where it is set beside ours. Words name the
 *             file, not a team: there is none (INT-AUT292-056).
 * Words only. Tests: tests/test_hub_fees_marketing.py.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubFees = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var KINDS = {
    commission: { id: "Commission", name: "Platform commission", says: "The platform's cut of each sale, less what came back on returns." },
    payment: { id: "Payment", name: "Payment processing", says: "What the platform takes for handling the buyer's payment." },
    programme: { id: "Programme", name: "Voucher and free shipping fees", says: "Taken on each order, because we joined the platform's voucher and free shipping offers." },
    shipping: { id: "Shipping", name: "Shipping we paid", says: "What we were charged for shipping, after what the buyer and the platform paid." },
    affiliate: { id: "Affiliate", name: "Affiliate commission", says: "For people who brought us the buyer through their own link." },
    other: { id: "Other", name: "Corrections and small fees", says: "Corrections, claims for lost parcels, and small fees without a line of their own." },
    fresh: { id: "New orders, fees not split yet", name: "Fees not split yet", says: "All fees of orders without the platform's payout report. When one comes in, they move into the other lines." }
  };
  var COST_FILE = { name: "the monthly marketplace cost file", margin: "the marketplace cost file's net margin" };
  // What AutoCount's own name of a fee tells. The first that fits counts: affiliate commission is no platform commission.
  var BACK = /rebate|refund|reversal/i, OWN = [[/affiliate/i, "affiliate"], [/commission/i, "commission"], [/transaction|payment/i, "payment"], [/shipping|delivery/i, "shipping"], [/service/i, "programme"]];
  function line(id) {
    id = String(id);
    var known = Object.keys(KINDS).filter(function (k) { return KINDS[k].id === id; })[0];
    if (known) return { name: KINDS[known].name, says: KINDS[known].says };
    var own = OWN.filter(function (x) { return x[0].test(id); })[0];
    return { name: id, says: BACK.test(id) ? "The platform gave this back to us. AutoCount's own name." : own ? KINDS[own[1]].says + " AutoCount's own name." : "AutoCount's own name. Nobody has explained this fee yet: ask the Hub's owner." };
  }
  return { KINDS: KINDS, COST_FILE: COST_FILE, line: line };
});
