/* XB Performance Hub: which tables are wider than their panel (#292 row 130).
 *
 * watch({ view }): marks each .scroll box in the view with .wide while its table is wider than the box. On a phone a wide
 * table's name column is made as wide as the room that is left beside the last column that fits whole (--name on the box),
 * so no figure is cut at the edge. hub_look.css does the rest: headings that stay in view on a computer, right under the menu
 * (--bar-h, hub_place.js), row names on a phone. It looks again after every draw, and when the view changes size.
 * -> look(), to look at once.
 */
(function (root) {
  "use strict";
  // widths: each column's width; at: the name column; room: the box's width; held: the width of a last column that stays at
  // the right edge (Consignment's Export), else 0. -> the name column's width, or null when not even one figure fits beside it.
  function nameWidth(widths, at, room, held) {
    if (held) { widths = widths.slice(0, -1); room -= held; }
    var used = 0, figures = 0;
    for (var i = 0; i < widths.length && used + widths[i] <= room; i++) { used += widths[i]; if (i > at && widths[i]) figures++; }
    return figures ? Math.floor(widths[at] + room - used) : null;
  }
  function nameOf(table, room) {
    var h = table.tHead, r = h && h.rows.length ? h.rows[h.rows.length - 1].cells : [], last = r.length ? getComputedStyle(r[r.length - 1]) : null;
    var widths = Array.prototype.map.call(r, function (c) { return c.getBoundingClientRect().width; });   // a hidden column is 0 wide
    return nameWidth(widths, table.classList.contains("pin2") ? 1 : 0, room, last && last.position === "sticky" && last.right === "0px" ? widths[widths.length - 1] : 0);
  }
  function watch(o) {
    var queued = false, phone = matchMedia("(max-width: 640px)");
    function look() {
      queued = false;
      var boxes = Array.prototype.slice.call(o.view.querySelectorAll(".scroll"));
      // Measured without the mark, all together, so one table's mark never changes the next one's measure. A box that scrolls only
      // with the mark would lose its place meanwhile, so it gets it back at the end.
      var at = boxes.map(function (b) { return [b.scrollLeft, b.scrollTop]; });
      boxes.forEach(function (b) { b.classList.remove("wide"); b.style.removeProperty("--name"); });
      var wide = boxes.map(function (b) { var t = b.querySelector("table"); return !!t && b.clientWidth > 0 && t.offsetWidth > b.clientWidth + 1; });
      boxes.forEach(function (b, i) { b.classList.toggle("wide", wide[i]); });
      if (phone.matches) {
        var names = boxes.map(function (b, i) {
          return wide[i] ? nameOf(b.querySelector("table"), b.clientWidth) : null;
        });
        boxes.forEach(function (b, i) { if (names[i]) b.style.setProperty("--name", names[i] + "px"); });
      }
      boxes.forEach(function (b, i) { if (at[i][0] || at[i][1]) { b.scrollLeft = at[i][0]; b.scrollTop = at[i][1]; } });
    }
    function ask() { if (!queued) { queued = true; requestAnimationFrame(look); } }
    new MutationObserver(ask).observe(o.view, { childList: true, subtree: true });
    var size = new ResizeObserver(ask);
    size.observe(o.view);
    o.view.addEventListener("toggle", ask, true);   // a closed part that opens shows its tables for the first time
    look();
    return look;
  }
  var api = { watch: watch, nameWidth: nameWidth };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubFit = api;
})(typeof self !== "undefined" ? self : this);
