/*
 * The "How this is worked out" box of the XB Performance Hub (#292). Pure functions, no DOM.
 *
 * One box per table or section holds every note of it. A note is the plain text the figures carry (`how` in
 * hub_metrics.js): the rule in words, then "Here: " and the sums with the real numbers. The box lays that text out:
 * the figure's name in bold beside its formula, then the sums as a list, grouped by the row they belong to. The text
 * itself is not changed; only the "; " and " | " between list items go, because each has a line of its own.
 *
 * Contract:
 *   box(notes, opts) -> HTML of one closed box, or "" when there is nothing to say. A note is a text or
 *     { label, text }. opts.extras: more lines at the end (for example the workbook names); opts.cls: extra classes.
 *   guide(entry, id) -> HTML of the closed box that explains a whole view (hub_words.js GUIDES).
 *   parse(text) -> [{ type: "def", name, text } | { type: "text", text } | { type: "work", groups: [{ label, sums:
 *     [{ name, sum }] }] }]. The words of the blocks, in order, are the words of the text; a row's name that is
 *     repeated before each of its sums is there once, as the group's label.
 */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.XBHubNotes = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";
  var TITLE = "How this is worked out", HERE = "Here: ";
  // Longer than this before the "=" is a sentence, not a figure's name.
  var NAME_MAX = 60;

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; });
  }

  // The places of a separator outside brackets.
  function cuts(text, isCut) {
    var depth = 0, out = [];
    for (var i = 0; i < text.length; i++) {
      var c = text.charAt(i);
      if (c === "(") depth++;
      else if (c === ")") depth = Math.max(0, depth - 1);
      else if (!depth && isCut(i)) out.push(i);
    }
    return out;
  }
  function pieces(text, at, before, after) {
    var out = [], from = 0;
    at.forEach(function (i) { out.push(text.slice(from, i + before)); from = i + after; });
    out.push(text.slice(from));
    return out.filter(function (p) { return p.trim(); });
  }
  function sentences(text) {
    return pieces(text, cuts(text, function (i) { return text.charAt(i) === "." && /^\s+\S/.test(text.slice(i + 1, i + 3)) && /[A-Z0-9"(]/.test(text.charAt(i + 2)); }), 1, 1);
  }
  function clauses(text) {
    return pieces(text, cuts(text, function (i) { return text.charAt(i) === ";" && text.charAt(i + 1) === " "; }), 0, 2);
  }

  // The rule in words -> definitions and plain sentences.
  function ruleBlocks(text) {
    var out = [];
    function plain(t, gap) {
      var last = out[out.length - 1];
      if (last && last.type === "text") last.text += (gap || " ") + t; else out.push({ type: "text", text: t });
    }
    sentences(text).forEach(function (s) {
      var opened = false;
      clauses(s.trim()).forEach(function (c, i) {
        c = c.trim();
        var eq = cuts(c, function (i) { return c.substr(i, 3) === " = "; })[0], name = eq === undefined ? "" : c.slice(0, eq);
        // "from the sales feed: sales = ...": the words before the colon are not part of the name.
        var lead = name.lastIndexOf(": ") + 1;
        if (name.slice(lead).trim() && name.length - lead <= NAME_MAX) {
          if (lead) plain(name.slice(0, lead));
          out.push({ type: "def", name: name.slice(lead).trim(), text: c.slice(eq + 1) });
          opened = true;
        } else if (opened) out[out.length - 1].text += "; " + c;
        else plain(c, i ? "; " : " ");
      });
    });
    return out;
  }

  // "Shopee 74.50 / 150.00 = 49.67%" -> the name before the first figure, and the sum.
  function sumOf(text) {
    var m = /^(\D*?[^\s\d(-])\s+(\(*-?\d.*|n\/a.*)$/.exec(text);
    return m ? { name: m[1], sum: m[2] } : { name: "", sum: text };
  }
  function workBlock(text) {
    var groups = [];
    text.split(" | ").forEach(function (part) {
      clauses(part).forEach(function (c, i) {
        c = c.trim();
        var at = cuts(c, function (j) { return c.charAt(j) === ":" && c.charAt(j + 1) === " "; })[0];
        var label = at === undefined || c.slice(0, at).indexOf(" = ") >= 0 ? null : c.slice(0, at), last = groups[groups.length - 1];
        var sum = sumOf(label === null ? c : c.slice(at + 2));
        if (last && (label === null ? i > 0 : last.label === label)) last.sums.push(sum);
        else groups.push({ label: label || "", sums: [sum] });
      });
    });
    return { type: "work", groups: groups };
  }
  // The sums end at the first full stop after a figure, a % or a bracket that a new sentence follows.
  function workEnd(text) {
    var m = /[\d%)]\.\s+(?=[A-Z])/.exec(text);
    return m ? m.index + 2 : text.length;
  }

  function parse(text) {
    var rest = String(text === null || text === undefined ? "" : text).trim(), out = [];
    while (rest) {
      var at = rest.indexOf(HERE) === 0 ? 0 : rest.indexOf(". " + HERE) + 2;
      if (at === 1) return out.concat(ruleBlocks(rest));
      out = out.concat(ruleBlocks(rest.slice(0, at)));
      rest = rest.slice(at + HERE.length);
      var end = workEnd(rest);
      out.push(workBlock(rest.slice(0, end).trim()));
      rest = rest.slice(end).trim();
    }
    return out;
  }

  // Blocks are joined with a space, so copied or read-out text keeps its words and figures apart.
  function blockHtml(b) {
    if (b.type === "def") return '<p class="note-def"><b>' + esc(b.name) + "</b> " + esc(b.text) + "</p>";
    if (b.type === "text") return "<p>" + esc(b.text) + "</p>";
    return '<div class="note-work"><span class="note-here">Here:</span> <div class="note-groups">' + b.groups.map(function (g) {
      return '<div class="note-group">' + (g.label ? "<b>" + esc(g.label) + "</b>: " : "") + "<ul>" + g.sums.map(function (s) {
        return "<li>" + (s.name ? '<span class="note-name">' + esc(s.name) + "</span> " : "") + '<span class="note-sum">' + esc(s.sum) + "</span></li>";
      }).join(" ") + "</ul></div>";
    }).join(" ") + "</div></div>";
  }
  function box(notes, opts) {
    opts = opts || {};
    var rows = (notes || []).map(function (n) {
      var text = n && typeof n === "object" ? n.text : n, label = n && typeof n === "object" ? String(n.label || "") : "";
      if (!text || !String(text).trim()) return "";
      // A label that starts with the figure's own name ("Net sales (ex-GST)") takes its place, so it is there once.
      var blocks = parse(text), first = blocks[0];
      if (label && first.type === "def" && label.toLowerCase().indexOf(first.name.toLowerCase()) === 0) { first.name = label; label = ""; }
      return '<li class="note-row">' + (label ? '<h4 class="note-label">' + esc(label) + "</h4> " : "") +
        blocks.map(blockHtml).join(" ") + "</li>";
    }).filter(Boolean).join(" ");
    var extras = (opts.extras || []).filter(Boolean).map(function (x) { return '<p class="note">' + esc(x) + "</p>"; }).join(" ");
    if (!rows && !extras) return "";
    return '<details class="how-t how-box' + (opts.cls ? " " + esc(opts.cls) : "") + '"><summary>' + TITLE + "</summary> " +
      (rows ? '<ul class="how-notes">' + rows + "</ul> " : "") + extras + "</details>";
  }

  /* guide(entry, id): one closed box that explains a whole view, from GUIDES in hub_words.js:
   *   { answers, steps: [[name, text]] (five at most), example: { title, cols, rows: [[name, figure, ...]], key: [names in bold], note }, missing }.
   * A table whose data-box is the id puts what its columns mean at the end of it (xb_columns.js). */
  function guide(entry, id) {
    var x = entry.example;
    return '<details class="how-t how-box guide" id="' + esc(id) + '"><summary>' + TITLE + '</summary> <p class="guide-answers"><strong>' + esc(entry.answers) + "</strong></p> <ol>" + entry.steps.map(function (s) { return "<li><b>" + esc(s[0]) + ":</b> " + esc(s[1]) + "</li>"; }).join(" ") + "</ol> <h4>" + esc(x.title) + "</h4> " +
      '<div class="scroll"><table class="in" data-dressed data-noexport><thead><tr><th data-nosort></th>' + x.cols.map(function (c) { return '<th class="n" data-nosort>' + esc(c) + "</th>"; }).join("") + "</tr></thead><tbody>" + x.rows.map(function (r) {
        return "<tr" + (x.key.indexOf(r[0]) >= 0 ? ' class="key"' : "") + '><th scope="row">' + esc(r[0]) + "</th>" + r.slice(1).map(function (v) { return '<td class="n">' + esc(v) + "</td>"; }).join("") + "</tr>";
      }).join("") + "</tbody></table></div> <p>" + esc(x.note) + "</p> <p>" + esc(entry.missing) + '</p> <details class="more"><summary>What each column means</summary><dl class="colmeans"></dl></details></details>';
  }

  /* tuck(view): the lines of text that stand open between the figures of a view go under "How this is worked out": the next box of the
   * same part, else the one before it, else one of a part in it, else a new one at its end. A line that reports something missing or wrong, or a figure that leaves something
   * out, is marked data-keep where it is made, has <strong> words or is a status, and stays where it is; so does the line beside a title, and all text of a form, a box or a table. */
  function near(p, part, own) {
    var next = null, last = null;
    // A chart's part (.sc) is drawn anew by itself, so only its own lines go into its box.
    Array.prototype.forEach.call(part.querySelectorAll("details.how-box"), function (b) {
      if (own ? b.closest(".sc, .split, section.panel, dialog") !== part : b.closest(".sc, dialog")) return;
      if (p.compareDocumentPosition(b) & 4) next = next || b; else last = b;
    });
    return next || last;
  }
  function tuck(view) {
    var each = function (l, f) { Array.prototype.forEach.call(l, f); };
    each(view.querySelectorAll("p.note, p.facts, .under-total"), function (p) {
      if (p.closest("details, dialog, table, form, li, .panel-head, .banner, .xbc, .order, .inrow, .picks, .xbc-panel, .sc-month")) return;
      if (p.matches("[data-keep], [role=status]") || p.querySelector("a, button") || (p.querySelector("strong") && !p.matches("[data-basis], .under-total"))) return;
      var part = p.closest(".sc, .split, section.panel") || view, box = near(p, part, true) || near(p, part, false);
      if (!box) { part.insertAdjacentHTML("beforeend", '<details class="how-t how-box"><summary>' + TITLE + "</summary></details>"); box = part.lastElementChild; }
      // In the order they stood in, in front of what the box says itself.
      var at = box.querySelector(":scope > .tucked");
      if (!at) { box.querySelector("summary").insertAdjacentHTML("afterend", '<div class="tucked"></div>'); at = box.querySelector(":scope > .tucked"); }
      at.appendChild(p);
    });
  }

  return { TITLE: TITLE, parse: parse, box: box, guide: guide, tuck: tuck };
});
