/* XB Performance Hub: the Consignment page's figures and the vendor's file (#197 row 13, slice S2).
 *
 * Pure functions only: no DOM, no network, no clock, no module state. The private Hub page embeds this file
 * unchanged. It reads the monthly consignment files of the nightly stock export (scripts/autocount_consignment_month.py,
 * layout in AC2_DATA_GUIDE.md) and gives the page its months, one row per vendor, the items to fix and one Excel
 * file per vendor (for XBHubXlsx.build). tests/test_hub_consignment.py runs it with Node on files built by that script.
 *
 * On screen a row adds up: sold - returned + issued + late = total. The file's own `sold` already has the returns
 * taken off, so they are put back here. A vendor's file holds one Quantity (the total) and nothing about how it is
 * made up (owner decision INT-AUT197-006), and only a closed month has one. A file that does not add up is refused.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubConsignment = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var SCHEMA = "xb.ac2.consignment_month", VERSION = 1;
  var OPEN_NAME = "consignment_mtd.json.gz";
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var UNITS = ["sold", "returned", "issued", "late_sold", "late_issued", "adjusted_out", "qty"];
  var NAME_MAX = 100;                 // a longer vendor name is cut, so the month in the file name never is

  var REASONS = {
    no_vendor: { why: "No vendor: it is on no Purchase Consignment", fix: "Key the vendor's Purchase Consignment with this item." },
    two_vendors: { why: "On the Purchase Consignments of two or more vendors", fix: "Correct the wrong Purchase Consignment." },
    other_group: { why: "On a Purchase Consignment, but its item group is not a consignment group", fix: "Correct the item group, or the Purchase Consignment." },
    not_consignment: { why: "No longer a consignment item, with units no vendor was told about or that changed since", fix: "Check why the item changed. If that is wrong, undo it. If it is right, settle these units with the vendor by hand, once." }
  };

  function fail(code, msg) { var e = new Error(msg || code); e.code = code; return e; }
  function bad(msg) { return fail("consign_unreadable", msg); }
  function tidy(n) { var r = Math.round(n * 1e6) / 1e6; return r === 0 ? 0 : r; }        // adding part units leaves no 0.30000000000000004
  function natural(a, b) { return a.localeCompare(b, "en", { numeric: true, sensitivity: "base" }) || (a < b ? -1 : a > b ? 1 : 0); }
  function isMonth(s) { return typeof s === "string" && /^\d{4}-(0[1-9]|1[0-2])$/.test(s); }
  function monthLabel(ym) { return MONTHS[+ym.slice(5, 7) - 1] + " " + ym.slice(0, 4); }
  function dayLabel(iso) { return +iso.slice(8, 10) + " " + monthLabel(iso); }

  // Builds that stopped on a lost or damaged private record. They list no month, though earlier ones may be final, and
  // no later night puts it right: the record has to be restored.
  var NEEDS_RESTORE = ["consignment_record_failed", "consignment_status_failed"];

  /* months(manifest): the months that can be shown, the open one first, then the closed ones, newest first.
   * state "not_ready": no month to show yet. "needs_restore": none can be shown until the owner restores the private
   * record. first: the month to open on (the newest closed one).
   * failed: last night's consignment part did not finish; closed months are still right. missing: closed months the
   * manifest names without a file. */
  function months(man) {
    var block = man && man.consignment, files = {}, out = [], missing = [];
    if (!block) return { state: "not_ready", months: [], first: null, failed: false, missing: [] };
    function list(v) { return Array.isArray(v) ? v : []; }
    list(man.files).forEach(function (f) { if (f && typeof f.name === "string") files[f.name] = f; });
    var closed = list(block.closed_months).filter(isMonth).sort().reverse();
    if (isMonth(block.month_to_date) && files[OPEN_NAME]) out.push({ key: "mtd", month: block.month_to_date, closed: false, label: monthLabel(block.month_to_date) + " (still open)", file: files[OPEN_NAME] });
    closed.forEach(function (m) {
      var f = files["consignment_" + m + ".json.gz"];
      if (f) out.push({ key: m, month: m, closed: true, label: monthLabel(m) + " (final)", file: f });
      else missing.push(monthLabel(m));
    });
    var final = out.filter(function (m) { return m.closed; })[0];
    var none = NEEDS_RESTORE.indexOf(block.failure_class) >= 0 ? "needs_restore" : "not_ready";
    return { state: out.length ? "ready" : none, months: out, first: out.length ? (final || out[0]).key : null, failed: block.status !== "published", missing: missing };
  }

  /* notReady(list): what the page and the chat say when `list` (from months) is "not_ready". After a night that did
   * not finish it cannot tell a passing fault from a final month's file that is lost for good: then no night puts it
   * right, so it says when to tell the owner. */
  function notReady(list) {
    if (!list.failed) return { page: "The nightly stock export does not write the consignment files yet, so there are no figures to show. This page fills in by itself after the first night it does.",
      chat: "The consignment files are not written yet: no consignment figures." };
    var then = " If it stays like this for two days, tell the owner: a final month's file may be lost and need restoring.";
    return { page: "Last night's consignment files could not be made, so there is no month to show. This page fills in by itself after the next good night." + then,
      chat: "No consignment figures: last night's consignment files could not be made." + then };
  }

  // One table of the file as objects, fields found by name.
  function table(raw, name) {
    var fields = raw[name === "rows" ? "fields" : name === "items" ? "item_fields" : name + "_fields"], rows = raw[name];
    if (!Array.isArray(fields) || !Array.isArray(rows)) throw bad("no " + name + " table");
    return rows.map(function (r) {
      if (!Array.isArray(r) || r.length !== fields.length) throw bad("a " + name + " row does not match its fields");
      var o = {};
      fields.forEach(function (f, i) { o[f] = r[i]; });
      return o;
    });
  }
  function numbers(row, names) {
    names.forEach(function (k) { if (typeof row[k] !== "number" || !isFinite(row[k])) throw bad(k + " is not a number"); });
  }
  function at(list, i, what) {
    if (typeof i !== "number" || !(i in list)) throw bad("a row names no " + what);
    return list[i];
  }
  // The figures the screen shows for one row of the file.
  function screenUnits(r) {
    numbers(r, UNITS);
    if (tidy(r.sold + r.issued + r.late_sold + r.late_issued - r.qty) !== 0) throw bad("a quantity is not the sum of its parts");
    return { sold: tidy(r.sold + r.returned), returned: r.returned, issued: r.issued, late: tidy(r.late_sold + r.late_issued), total: r.qty };
  }
  function addUp(rows) {
    var t = { sold: 0, returned: 0, issued: 0, late: 0, total: 0 };
    rows.forEach(function (r) { Object.keys(t).forEach(function (k) { t[k] = tidy(t[k] + r[k]); }); });
    return t;
  }
  function moved(r) { return UNITS.some(function (k) { return k !== "adjusted_out" && r[k]; }); }

  /* parse(raw, want): one month file, checked. want ({ month, closed }, optional) is the month that was picked.
   * Throws consign_version for a newer file and consign_unreadable for anything that is not a sound month file. */
  function parse(raw, want) {
    if (!raw || raw.schema !== SCHEMA) throw bad("not a consignment month file");
    if (raw.schema_version !== VERSION) throw fail("consign_version", "a newer consignment file");
    if (!isMonth(raw.month) || typeof raw.month_closed !== "boolean" || !/^\d{4}-\d{2}-\d{2}$/.test(raw.through_day || "")) throw bad("no month, closed flag or last day");
    if (want && (want.month !== raw.month || want.closed !== raw.month_closed)) throw bad("the file holds another month");
    if (!Array.isArray(raw.vendors) || !raw.counts) throw bad("no vendors or counts");
    var items = table(raw, "items"), counts = raw.counts;
    var lateFrom = {}, byVendor = {}, adjusted = [];
    function itemAt(i) { return at(items, i, "item"); }

    table(raw, "late").forEach(function (l) {
      numbers(l, ["sold", "issued"]);
      if (!isMonth(l.month)) throw bad("a late row has no month");
      var units = tidy(l.sold + l.issued), code = itemAt(l.item).code;
      if (l.sold || l.issued) (lateFrom[code] = lateFrom[code] || []).push({ month: monthLabel(l.month), units: units });
    });
    function line(r, units) {
      var i = itemAt(r.item);
      return Object.assign({ code: i.code, desc: i.description || "", desc2: i.desc2 || "", lateFrom: lateFrom[i.code] || [] }, units);
    }

    var rows = table(raw, "rows"), sums = {}, seen = {};
    rows.forEach(function (r) {
      var name = at(raw.vendors, r.vendor, "vendor"), l = line(r, screenUnits(r));
      seen[r.vendor] = 1;
      UNITS.forEach(function (k) { sums[k] = tidy((sums[k] || 0) + r[k]); });
      if (r.adjusted_out) adjusted.push({ code: l.code, desc: l.desc, vendor: name, units: r.adjusted_out });
      if (moved(r)) (byVendor[r.vendor] = byVendor[r.vendor] || []).push(l);
    });
    UNITS.forEach(function (k) { if (tidy((sums[k] || 0) - counts[k]) !== 0) throw bad("the rows do not add up to the file's " + k); });
    if (rows.length !== counts.rows || Object.keys(seen).length !== counts.vendors_with_units) throw bad("rows are missing");

    var toFix = table(raw, "to_fix").map(function (r) {
      var reason = REASONS[r.reason];
      if (!reason || !Array.isArray(r.pc_vendors)) throw bad("an item to fix has no known reason");
      // The vendor last told about the item: a name, or null when none was. A file of the older export has no such field.
      var told = r.reported_vendor, left = r.reason === "not_consignment";
      if (told !== undefined && told !== null && (typeof told !== "string" || !told)) throw bad("the vendor last told is not a name");
      var l = line(r, screenUnits(r)), fix = left && told ? reason.fix.split("with the vendor").join("with " + told + ", the last vendor told about it,") : reason.fix;
      // Units of a month a vendor was told about stay on this list in every later month, settled or not. With no
      // vendor told they are listed once.
      if (left && told !== null && l.lateFrom.length) fix += " Units of " + l.lateFrom.map(function (m) { return m.month; }).join(", ") + " stay on this list every month: if they are already settled, leave them.";
      return Object.assign(l, { reason: r.reason, why: reason.why, fix: fix, vendors: left && told ? [told] : r.pc_vendors.map(function (v) { return at(raw.vendors, v, "vendor"); }) });
    }).sort(function (a, b) { return Math.abs(b.total) - Math.abs(a.total) || natural(a.code, b.code); });
    var toFixUnits = addUp(toFix).total;
    if (toFix.length !== counts.to_fix_items || tidy(toFixUnits - counts.to_fix_units) !== 0) throw bad("items to fix are missing");

    // A vendor named on an item to fix may be owed those units, so it is not one with no units.
    var vendors = [], quiet = [], named = {};
    toFix.forEach(function (f) { f.vendors.forEach(function (name) { named[name] = 1; }); });
    raw.vendors.forEach(function (name, i) {
      if (!byVendor[i]) { if (!named[name]) quiet.push(name); return; }
      var list = byVendor[i].sort(function (a, b) { return natural(a.code, b.code); });
      vendors.push(Object.assign({ name: name, items: list, lines: list.filter(function (l) { return l.total; }).length }, addUp(list)));
    });
    vendors.sort(function (a, b) { return natural(a.name, b.name); });

    return {
      month: raw.month, label: monthLabel(raw.month), closed: raw.month_closed, throughDay: raw.through_day,
      period: monthLabel(raw.month) + ", 1 " + monthLabel(raw.month) + " to " + dayLabel(raw.through_day), through: dayLabel(raw.through_day),
      vendors: vendors, quiet: quiet.sort(natural), totals: addUp(vendors), toFix: toFix, toFixUnits: toFixUnits, adjusted: adjusted,
      ownStock: table(raw, "own_stock").map(function (r) {
        numbers(r, ["sold", "issued"]);
        var i = itemAt(r.item);
        return { code: i.code, desc: i.description || "", vendor: r.vendor === null ? "" : at(raw.vendors, r.vendor, "vendor"), month: monthLabel(r.month), units: tidy(r.sold + r.issued) };
      }),
      vendorChanged: table(raw, "vendor_changed").map(function (r) {
        numbers(r, ["units"]);
        var i = itemAt(r.item);
        return { code: i.code, desc: i.description || "", from: String(r.reported_vendor), to: String(r.vendor), units: r.units };
      })
    };
  }

  // ---- The vendor's file. `v` is the vendor's place in model.vendors.
  function forFile(model, v) {
    if (!model.closed) throw fail("consign_open", "an open month has no vendor file");
    var vendor = model.vendors[v];
    if (!vendor || !vendor.lines) throw fail("consign_empty", "nothing to report for this vendor");
    return vendor;
  }
  function exportTitle(model, v) {
    return forFile(model, v).name.slice(0, NAME_MAX).trim() + " Sales Report " + model.label;
  }
  function exportBook(model, v) {
    var vendor = forFile(model, v);
    function text(s) { return s ? { t: "s", v: s } : null; }
    function units(n) { return { t: "n", v: n, fmt: n % 1 ? "#,##0.00" : "#,##0" }; }
    var rows = vendor.items.filter(function (i) { return i.total; }).map(function (i) { return [text(i.code), text(i.desc), text(i.desc2), units(i.total)]; });
    rows.push([text("Total"), null, null, units(vendor.total)]);
    return { sheets: [{ name: "Sales Report " + model.label, columns: [{ label: "SKU" }, { label: "Description" }, { label: "Description 2" }, { label: "Quantity" }], rows: rows }] };
  }

  // ---- What Ask Claude may read of the month on screen: every total, and the item lines that fit. The chat refuses
  // a view over 31,000 bytes, so long lists are cut to their largest lines and say how many are not listed.
  var SNAPSHOT_MAX = 28000, LINES = [Infinity, 40, 15, 5, 0];
  function bytes(o) { return new TextEncoder().encode(JSON.stringify(o)).length; }
  function snapshotAt(model, max) {
    function units(r) { return { sold_before_returns: r.sold, returned: r.returned, stock_issues: r.issued, late_units: r.late, total_units: r.total }; }
    function withItem(i) { return Object.assign({ item: i.code, description: i.desc }, units(i), i.lateFrom.length ? { late_from: i.lateFrom } : {}); }
    function largest(list) { return max === Infinity ? list : list.slice().sort(function (a, b) { return Math.abs(b.total) - Math.abs(a.total) || natural(a.code, b.code); }).slice(0, max); }
    return {
      period: model.period,
      status: model.closed ? "final: this month is closed and never changes" : "still open: figures to " + model.through + ", replaced every night, not for invoicing",
      meaning: "Units only, no prices. total = sold - returned + stock issues + late units (units of an earlier month found after it closed).",
      vendors: model.vendors.map(function (v) {
        var list = largest(v.items);
        return Object.assign({ vendor: v.name }, units(v), { items: list.map(withItem), items_not_listed: v.items.length - list.length });
      }),
      totals: units(model.totals), vendors_with_no_units: model.quiet,
      items_to_fix: {
        items: model.toFix.length, units: model.toFixUnits, meaning: "consignment items whose vendor is not clear in AutoCount: in no vendor's figures",
        list: largest(model.toFix).map(function (f) { return Object.assign(withItem(f), { reason: f.why, what_to_do: f.fix, vendors: f.vendors }); }), not_listed: Math.max(0, model.toFix.length - max)
      }
    };
  }
  // level: 0 the fullest; a higher one asks for less.
  function snapshot(model, level) {
    for (var i = Math.min(level || 0, LINES.length - 1); ; i++) {
      var out = snapshotAt(model, LINES[i]);
      if (i === LINES.length - 1 || bytes(out) <= SNAPSHOT_MAX) return out;
    }
  }

  return { months: months, notReady: notReady, parse: parse, exportTitle: exportTitle, exportBook: exportBook, snapshot: snapshot };
});
