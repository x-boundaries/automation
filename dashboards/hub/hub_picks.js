/* XB Performance Hub: what its filters open on (#292 row 115).
 *
 * Embedded in the private Hub page by scripts/dashboard_embed.py. tests/test_hub_picks.py runs it with Node.
 * Pure: no DOM, no network, no clock.
 *
 * Owner, 24 Dec 2026: every filter that has an "All" choice opens on All. Each of them is one line of FILTERS, and the
 * page takes its first choice (option, options), its start (start) and its way back to All (all, clear) from that line,
 * so they cannot differ. The one exception is the channel of Items and brands: it opens on Shopee and Lazada, because
 * the steps of the margin are theirs (owner, INT-AUT520-030); All is still its first choice. A picker without an All (a month, a season, a period of Sizes and colours) is not here: the
 * page sets its start itself, in rest.
 *
 *   start("state" | "top", rest) -> what the page opens with: rest and the start of each filter kept there. A rest that
 *                             sets a listed filter itself is refused (pick_owned), so the page cannot open on it.
 *   option(id)             -> { value, label } of the All choice
 *   options(id, list)      -> the filter's list with that choice first, once (a filter of several picks, whose All is
 *                             an empty list, shows option(id).label instead)
 *   clear(picks, ids)      -> picks, with those filters back on All
 *   OPENS                  -> where each "Open ..." button of Home goes, by the item's page (HM.homeAttention): { page, sub }
 *   fromHome(state, top, to) -> both, as a page opened from Home starts. to: { page, sub, month, from, to: the days Home counted (Top sellers),
 *                             only: "soldOut" (the products of the sold-out alert) or "topSellers" (the best sellers Home looked at) }.
 *                             It shows what Home counted: every channel, platform and brand, no search words, one row per style
 *   settleBuying(picks, items, channels) -> picks, with each Buying pick that the items no longer hold back on All
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubPicks = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  // Filter id: [the page's object that holds the pick, its name there, the value of All, the words of All, what it opens on when that is not All].
  var FILTERS = {
    channels: ["state", "channels", [], "All channels"],
    platform: ["state", "platform", "all", "Shopee and Lazada"],
    iChan: ["state", "iChan", "all", "All channels", "marketplace"],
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
    bDates: ["state", "bDates", "all", "All days"],
    bShow: ["state", "bShow", "all", "All products"]
  };
  var IDS = Object.keys(FILTERS);

  function all(id) { var v = FILTERS[id][2]; return Array.isArray(v) ? v.slice() : v; }
  function where(id) { return { in: FILTERS[id][0], key: FILTERS[id][1] }; }
  function opensOn(id) { return FILTERS[id][4] || all(id); }
  function option(id) { return { value: all(id), label: FILTERS[id][3] }; }
  function start(holder, rest) {
    var out = Object.assign({}, rest);
    IDS.forEach(function (id) {
      if (FILTERS[id][0] !== holder) return;
      if (Object.prototype.hasOwnProperty.call(out, FILTERS[id][1])) { var e = new Error("the start of " + id + " comes from hub_picks.js"); e.code = "pick_owned"; throw e; }
      out[FILTERS[id][1]] = opensOn(id);
    });
    return out;
  }
  function options(id, list) {
    var o = option(id), own = list.filter(function (x) { return x.value === o.value; })[0];
    return [Object.assign({}, own, o)].concat(list.filter(function (x) { return x.value !== o.value; }));
  }
  function clear(picks, ids) { ids.forEach(function (id) { picks[FILTERS[id][1]] = all(id); }); return picks; }

  // Home speaks of the whole company, so what its buttons open does too, whatever was picked there or on another page. Only the
  // page that opens starts again: the picks of the others stay.
  var OPENS = { sales: { page: "sales", sub: "summary" }, report: { page: "report", sub: "" }, checks: { page: "sales", sub: "issues" }, stock: { page: "sales", sub: "top" }, buying: { page: "buying", sub: "speed" }, inputs: { page: "inputs", sub: "files" } };
  function fromHome(state, top, to) {
    var restart = function (picks, ids) { ids.forEach(function (id) { picks[FILTERS[id][1]] = opensOn(id); }); };
    restart(state, ["channels", "platform"]);
    state.month = to.month;
    if (to.page === "buying") {
      restart(state, ["bChan", "bBrand", "bGender", "bCategory", "bStyle", "bSize", "bColour", "bDates", "bShow"]);
      state.bSort = "speed"; state.bCol = "";                    // "Missed sales only" leaves rows out too
      if (to.only) state.bShow = to.only;
      state.bLevel = "style";                                    // Home counts styles
    } else if (to.sub === "items") {
      restart(state, ["iChan", "iBrand"]); state.itemQuery = "";
    } else if (to.sub === "top") {
      restart(top, ["tChans"]); top.query = "";
      if (to.from) { top.from = to.from; top.to = to.to; }
      if (to.only) top.groupBy = "top20";
    }
  }

  // "See all its products" under a brand of Items and brands: all of them, whatever was searched for before.
  function brandItems(state, brand) { state.itemTab = "products"; state.itemBrand = brand; state.itemQuery = ""; state.itemOpen = ""; }

  function same(a, b) { return String(a || "").toUpperCase() === String(b || "").toUpperCase(); }
  // Brand, gender, category and style narrow each other in this order. A brand that is gone takes the picks under it along.
  var STEPS = [["bBrand", "brand"], ["bGender", "gender"], ["bCategory", "category"], ["bStyle", "styleCode"]];
  function settleBuying(picks, items, channels) {
    var pool = items;
    STEPS.forEach(function (s) {
      var v = picks[s[0]], left = v ? pool.filter(function (a) { return same(a[s[1]], v); }) : pool;
      if (v && !left.length) {
        clear(picks, s[0] === "bBrand" ? ["bBrand", "bGender", "bCategory", "bStyle", "bSize", "bColour"] : [s[0]]);
      } else pool = left;
    });
    if (channels.indexOf(picks.bChan) < 0) picks.bChan = all("bChan");
    return picks;
  }
  return { IDS: IDS, all: all, where: where, option: option, options: options, start: start, clear: clear, OPENS: OPENS, fromHome: fromHome, brandItems: brandItems, settleBuying: settleBuying };
});
