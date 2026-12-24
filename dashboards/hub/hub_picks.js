/* XB Performance Hub: what its filters open on (#292 row 115).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py. tests/test_hub_picks.py runs it with Node.
 * Pure: no DOM, no network, no clock.
 *
 * Owner, 24 Dec 2026: every filter that has an "All" choice opens on All. Each of them is one line of FILTERS, and the
 * page takes both its first choice (option) and its start (start) from that line, so the two cannot differ. A picker
 * without an All (a month, a season, a period of Sizes and colours) is not here: the page sets its start itself.
 *
 *   start("state" | "top") -> the picks to open with, by the name the page keeps them under
 *   option(id)             -> { value, label } of the All choice, the first in the filter's list
 *   settleBuying(picks, items, channels) -> picks, with each Buying pick that the items no longer hold back on All
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubPicks = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  // Filter id: [the page's object that holds the pick, its name there, the value of All, the words of All].
  var FILTERS = {
    channels: ["state", "channels", [], "All channels"],
    platform: ["state", "platform", "all", "Shopee and Lazada"],
    iChan: ["state", "iChan", "all", "All channels"],
    iBrand: ["state", "itemBrand", "", "All brands"],
    tChans: ["top", "chans", [], "All channels"],
    hYear: ["state", "hYear", "", "All years"],
    bChan: ["state", "bChan", "all", "All channels"],
    bBrand: ["state", "bBrand", "", "All brands"],
    bGender: ["state", "bGender", "", "All"],
    bCategory: ["state", "bCategory", "", "All"],
    bStyle: ["state", "bStyle", "", "All styles"],
    bSize: ["state", "bSize", "", "All sizes"],
    bColour: ["state", "bColour", "", "All colours"],
    bDates: ["state", "bDates", "all", "All days"]
  };
  var IDS = Object.keys(FILTERS);

  function all(id) { var v = FILTERS[id][2]; return Array.isArray(v) ? v.slice() : v; }
  function where(id) { return { in: FILTERS[id][0], key: FILTERS[id][1] }; }
  function option(id) { return { value: all(id), label: FILTERS[id][3] }; }
  function start(holder) {
    var out = {};
    IDS.forEach(function (id) { if (FILTERS[id][0] === holder) out[FILTERS[id][1]] = all(id); });
    return out;
  }

  function same(a, b) { return String(a || "").toUpperCase() === String(b || "").toUpperCase(); }
  // Brand, gender, category and style narrow each other in this order. A brand that is gone takes the picks under it along.
  var STEPS = [["bBrand", "brand"], ["bGender", "gender"], ["bCategory", "category"], ["bStyle", "styleCode"]];
  function settleBuying(picks, items, channels) {
    var pool = items;
    STEPS.forEach(function (s) {
      var v = picks[s[0]], left = v ? pool.filter(function (a) { return same(a[s[1]], v); }) : pool;
      if (v && !left.length) {
        (s[0] === "bBrand" ? ["bBrand", "bGender", "bCategory", "bStyle", "bSize", "bColour"] : [s[0]]).forEach(function (id) { picks[id] = all(id); });
      } else pool = left;
    });
    if (channels.indexOf(picks.bChan) < 0) picks.bChan = all("bChan");
    return picks;
  }
  return { IDS: IDS, all: all, where: where, option: option, start: start, settleBuying: settleBuying };
});
