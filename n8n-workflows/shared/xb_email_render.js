// The one source of the email renderer shared by the XB automation email senders.
//
// Edit this file only, then run:  python n8n-workflows/scripts/generate_email_render.py
// That copies each block below into the n8n Code nodes listed in the script; a test fails when a copy
// differs from this file (tests/test_xb_email_render.py).
//
// Pure functions: no I/O, no clock, no randomness. Every caller string is HTML-escaped and only ever
// placed in element text, never in an attribute, a URL or a style. Colours and widths come only from the
// fixed tables below, picked by enum values or the integer `bar`. Plain ASCII only in this file.

// ==== BEGIN xb_email_render.js block "report-check" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// Closed `report` input of a tier 2 (staff report) email. xbReportProblem(report) returns '' when the
// report is valid, otherwise one fixed code:
//   NOTICE_REPORT_TYPE  a value has the wrong type (not an object, array, string or integer)
//   NOTICE_REPORT_KEYS  an unknown key, or a required key missing
//   NOTICE_REPORT_TEXT  a string is not printable ASCII, too long, or blank where text is required
//   NOTICE_REPORT_LIMIT too many kpis, sections, columns, rows or notes, or over 60,000 characters of JSON
//   NOTICE_REPORT_VALUE an enum, `bar` or `delta` value outside its set, or cells that do not fit the columns
const XB_REPORT = {
  KEYS: ['headline', 'kpis', 'notes', 'period', 'sections', 'title'],
  KPI_KEYS: ['delta', 'label', 'note', 'tone', 'value'],
  KPI_REQUIRED: ['label', 'tone', 'value'],
  SECTION_KEYS: ['columns', 'heading', 'intro', 'kind', 'rows'],
  SECTION_REQUIRED: ['columns', 'heading', 'kind', 'rows'],
  COLUMN_KEYS: ['align', 'label'],
  ROW_KEYS: ['bar', 'cells', 'style', 'sub', 'tag', 'tones'],
  ROW_REQUIRED: ['cells'],
  KINDS: ['table', 'bullets'],
  TONES: ['none', 'pos', 'neg'],
  CELL_TONES: ['none', 'pos', 'neg', 'muted'],
  STYLES: ['none', 'item', 'muted', 'total', 'band_red', 'band_amber', 'band_navy'],
  ALIGNS: ['left', 'right'],
  MAX_KPIS: 4,
  MAX_SECTIONS: 6,
  MAX_COLUMNS: 4,
  MAX_ROWS: 25,
  MAX_NOTES: 4,
  MAX_TEXT: 200,
  MAX_CELL: 120,
  MAX_LABEL: 60,
  MAX_TAG: 40,
  MAX_JSON: 60000,
  DELTA_RE: /^[+=-][\x20-\x7E]{0,39}$/,
};

function xbReportProblem(report) {
  const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
  const keysOk = (obj, allowed, required) => {
    const keys = Object.keys(obj);
    return keys.every((k) => allowed.includes(k)) && required.every((k) => keys.includes(k));
  };
  // A printable ASCII string of min..max characters; `needText` also refuses an all-space string.
  const text = (v, max, needText) => typeof v === 'string' && /^[\x20-\x7E]*$/.test(v) && v.length <= max
    && (!needText || v.trim() !== '');
  const has = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
  let size;
  try {
    size = JSON.stringify(report).length;
  } catch (error) {
    return 'NOTICE_REPORT_TYPE';
  }
  if (!isObject(report)) return 'NOTICE_REPORT_TYPE';
  if (size > XB_REPORT.MAX_JSON) return 'NOTICE_REPORT_LIMIT';
  if (!keysOk(report, XB_REPORT.KEYS, XB_REPORT.KEYS)) return 'NOTICE_REPORT_KEYS';
  if (typeof report.title !== 'string' || typeof report.period !== 'string' || typeof report.headline !== 'string') {
    return 'NOTICE_REPORT_TYPE';
  }
  if (!text(report.title, XB_REPORT.MAX_TEXT, true) || !text(report.period, XB_REPORT.MAX_TEXT, false)
    || !text(report.headline, XB_REPORT.MAX_TEXT, true)) return 'NOTICE_REPORT_TEXT';
  if (!Array.isArray(report.kpis) || !Array.isArray(report.sections) || !Array.isArray(report.notes)) {
    return 'NOTICE_REPORT_TYPE';
  }
  if (report.kpis.length > XB_REPORT.MAX_KPIS || report.sections.length < 1
    || report.sections.length > XB_REPORT.MAX_SECTIONS || report.notes.length > XB_REPORT.MAX_NOTES) {
    return 'NOTICE_REPORT_LIMIT';
  }
  for (const kpi of report.kpis) {
    if (!isObject(kpi)) return 'NOTICE_REPORT_TYPE';
    if (!keysOk(kpi, XB_REPORT.KPI_KEYS, XB_REPORT.KPI_REQUIRED)) return 'NOTICE_REPORT_KEYS';
    for (const key of ['label', 'value', 'tone', 'delta', 'note']) {
      if (has(kpi, key) && typeof kpi[key] !== 'string') return 'NOTICE_REPORT_TYPE';
    }
    if (!text(kpi.label, XB_REPORT.MAX_LABEL, true) || !text(kpi.value, XB_REPORT.MAX_LABEL, true)) return 'NOTICE_REPORT_TEXT';
    if (has(kpi, 'note') && !text(kpi.note, XB_REPORT.MAX_CELL, true)) return 'NOTICE_REPORT_TEXT';
    if (!XB_REPORT.TONES.includes(kpi.tone)) return 'NOTICE_REPORT_VALUE';
    if (has(kpi, 'delta') && !XB_REPORT.DELTA_RE.test(kpi.delta)) return 'NOTICE_REPORT_VALUE';
  }
  for (const note of report.notes) {
    if (typeof note !== 'string') return 'NOTICE_REPORT_TYPE';
    if (!text(note, XB_REPORT.MAX_TEXT, true)) return 'NOTICE_REPORT_TEXT';
  }
  for (const section of report.sections) {
    if (!isObject(section)) return 'NOTICE_REPORT_TYPE';
    if (!keysOk(section, XB_REPORT.SECTION_KEYS, XB_REPORT.SECTION_REQUIRED)) return 'NOTICE_REPORT_KEYS';
    if (typeof section.heading !== 'string' || typeof section.kind !== 'string'
      || (has(section, 'intro') && typeof section.intro !== 'string')) return 'NOTICE_REPORT_TYPE';
    if (!text(section.heading, XB_REPORT.MAX_CELL, true)) return 'NOTICE_REPORT_TEXT';
    if (has(section, 'intro') && !text(section.intro, XB_REPORT.MAX_TEXT, true)) return 'NOTICE_REPORT_TEXT';
    if (!XB_REPORT.KINDS.includes(section.kind)) return 'NOTICE_REPORT_VALUE';
    if (!Array.isArray(section.columns) || !Array.isArray(section.rows)) return 'NOTICE_REPORT_TYPE';
    if (section.columns.length > XB_REPORT.MAX_COLUMNS || section.rows.length < 1
      || section.rows.length > XB_REPORT.MAX_ROWS) return 'NOTICE_REPORT_LIMIT';
    // A table has 1-4 columns and every row fills each one; a bullet list has no columns and one cell a row.
    const width = section.kind === 'table' ? section.columns.length : 1;
    if (section.kind === 'table' ? width < 1 : section.columns.length !== 0) return 'NOTICE_REPORT_VALUE';
    for (const column of section.columns) {
      if (!isObject(column)) return 'NOTICE_REPORT_TYPE';
      if (!keysOk(column, XB_REPORT.COLUMN_KEYS, XB_REPORT.COLUMN_KEYS)) return 'NOTICE_REPORT_KEYS';
      if (typeof column.label !== 'string' || typeof column.align !== 'string') return 'NOTICE_REPORT_TYPE';
      if (!text(column.label, XB_REPORT.MAX_LABEL, true)) return 'NOTICE_REPORT_TEXT';
      if (!XB_REPORT.ALIGNS.includes(column.align)) return 'NOTICE_REPORT_VALUE';
    }
    for (const row of section.rows) {
      if (!isObject(row)) return 'NOTICE_REPORT_TYPE';
      if (!keysOk(row, XB_REPORT.ROW_KEYS, XB_REPORT.ROW_REQUIRED)) return 'NOTICE_REPORT_KEYS';
      if (!Array.isArray(row.cells) || (has(row, 'tones') && !Array.isArray(row.tones))) return 'NOTICE_REPORT_TYPE';
      if (!row.cells.every((cell) => typeof cell === 'string')) return 'NOTICE_REPORT_TYPE';
      for (const key of ['sub', 'tag', 'style']) {
        if (has(row, key) && typeof row[key] !== 'string') return 'NOTICE_REPORT_TYPE';
      }
      if (has(row, 'bar') && typeof row.bar !== 'number') return 'NOTICE_REPORT_TYPE';
      if (row.cells.length !== width) return 'NOTICE_REPORT_VALUE';
      if (!row.cells.every((cell) => text(cell, XB_REPORT.MAX_CELL, false))) return 'NOTICE_REPORT_TEXT';
      if (row.cells[0].trim() === '') return 'NOTICE_REPORT_TEXT';
      if (has(row, 'sub') && !text(row.sub, XB_REPORT.MAX_TEXT, true)) return 'NOTICE_REPORT_TEXT';
      if (has(row, 'tag') && !text(row.tag, XB_REPORT.MAX_TAG, true)) return 'NOTICE_REPORT_TEXT';
      if (has(row, 'style') && !XB_REPORT.STYLES.includes(row.style)) return 'NOTICE_REPORT_VALUE';
      if (has(row, 'bar') && (!Number.isInteger(row.bar) || row.bar < 0 || row.bar > 100)) return 'NOTICE_REPORT_VALUE';
      if (has(row, 'bar') && section.kind !== 'table') return 'NOTICE_REPORT_VALUE';
      if (has(row, 'tones')) {
        if (row.tones.length !== width || !row.tones.every((t) => XB_REPORT.CELL_TONES.includes(t))) {
          return 'NOTICE_REPORT_VALUE';
        }
      }
    }
  }
  return '';
}
// ==== END xb_email_render.js block "report-check" ====

// ==== BEGIN xb_email_render.js block "render" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// Email rendering for the XB automation senders: a tier 1 alert or notice built from plain lines, a tier 2
// report built from a checked `report`, and the multipart/alternative MIME message the Gmail API sends.
// Every caller string passes through xbEsc and lands in element text only. Over XB_MAX_HTML characters the
// sender drops to the text-only message (Gmail clips messages over about 102 KB).
const XB_MAX_HTML = 80000;
// Design tokens: every colour, font, size and spacing value the builders below use, in this one place.
// The values are the approved mock values; a brand guide changes values here only. The builders hold no
// colour, font or px value of their own (tests/test_xb_email_render.py checks this).
const XB_TOKENS = {
  colour: {
    navy: '#1f3864', ink: '#101828', body: '#222222', soft: '#344054', grey: '#475467', muted: '#667085',
    faint: '#8a94a6', tag: '#98a2b3', rule: '#e4e7ec', hair: '#f0f2f5', tile: '#f2f5fa', zebra: '#f7f9fc',
    page: '#e9ecf1', frame: '#d9dee7', card: '#ffffff', onNavy: '#ffffff', green: '#067647', greenBg: '#e7f6ec',
    red: '#b42318', redBg: '#fde8e6', amber: '#93370d', amberBg: '#fef0c7', note: '#f9fafb', next: '#f4f6fa',
    bandText: '#d6deee', brand: '#b9c6e0',
  },
  font: {
    family: 'Arial,Helvetica,sans-serif',
    tiny: '11px', small: '12px', base: '13px', body: '14px', lead: '15px', headline: '19px', title: '22px',
    lineTitle: '1.25', lineHead: '1.3', lineTable: '1.35', lineList: '1.45', lineBody: '1.5',
    trackLabel: '0.4px', track: '0.5px', trackHeading: '0.6px', trackBrand: '2px',
  },
  size: {
    card: '640px', toneBar: '6px', shareBar: '4px', statusColumn: '56px', hairline: '1px', accent: '2px',
    nextBar: '3px', radius: '3px', tileRadius: '6px', pillRadius: '10px', tileGap: '6px',
  },
  space: {
    // tier 1 and shared
    page: '16px 8px', banner: '10px 20px', header: '18px 20px 6px 20px', section: '10px 20px 0 20px',
    footer: '16px 20px 18px 20px', footerRule: '10px', meta: '6px', headline: '10px', subline: '2px', badge: '3px 8px',
    block: '4px', listIndent: '18px', listItem: '3px', labelCell: '2px 14px 2px 0', valueCell: '2px 0',
    statusCell: '4px 0', nextBox: '9px 12px', nextMargin: '6px 0',
    // tier 2 report
    reportHeader: '18px 22px 16px 22px', reportTitle: '6px', reportPeriod: '4px', reportHeadline: '18px 22px 4px 22px',
    kpiRow: '12px 16px 4px 16px', tile: '12px 14px', tileLine: '4px', tileNote: '5px', pill: '2px 7px',
    sectionHead: '20px 22px 6px 22px', sectionRule: '5px', sectionBody: '4px 22px 0 22px', headCell: '6px 8px',
    cell: '8px', itemCell: '6px 8px', itemIndent: '20px', barGap: '5px', bulletItem: '4px',
    notesRow: '18px 22px 0 22px', notesBox: '10px 12px',
  },
  // Tone -> colour names: [bar, badge background, badge text].
  tone: {
    error: ['red', 'redBg', 'red'], warn: ['amber', 'amberBg', 'amber'], ok: ['green', 'greenBg', 'green'],
    info: ['navy', 'tile', 'navy'], test: ['amber', 'amberBg', 'amber'],
  },
  // Ops alert severity -> tone: ERROR red, WARN amber, INFO green.
  severity: { ERROR: 'error', WARN: 'warn', INFO: 'ok' },
};
const XB_C = XB_TOKENS.colour;
const XB_F = XB_TOKENS.font;
const XB_Z = XB_TOKENS.size;
const XB_S = XB_TOKENS.space;
const XB_FONT = 'font-family:' + XB_F.family + ';';
// Tone -> [bar colour, badge background, badge text colour].
const XB_TONE = Object.fromEntries(Object.entries(XB_TOKENS.tone).map(([tone, names]) => [tone, names.map((n) => XB_C[n])]));
// Status words that start a status row -> tone.
const XB_STATUS = { FAIL: 'error', ERROR: 'error', STOP: 'error', WARN: 'warn', OK: 'ok', CLEAN: 'ok' };
const XB_CELL_TONE = { none: '', pos: XB_C.green, neg: XB_C.red, muted: XB_C.muted };
// Row style -> [row background, cell style shared by every cell, first-cell extra style].
const XB_ROW = {
  none: ['', 'padding:' + XB_S.cell + ';border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.rule + ';vertical-align:top;',
    'font-weight:bold;'],
  item: ['', 'padding:' + XB_S.itemCell + ';border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.hair + ';vertical-align:top;',
    'padding-left:' + XB_S.itemIndent + ';'],
  muted: ['', 'padding:' + XB_S.cell + ';color:' + XB_C.grey + ';vertical-align:top;', 'font-size:' + XB_F.small + ';'],
  total: [XB_C.tile, 'padding:' + XB_S.cell + ';border-top:' + XB_Z.accent + ' solid ' + XB_C.navy
    + ';font-weight:bold;vertical-align:top;', ''],
  band_red: [XB_C.redBg, 'padding:' + XB_S.cell + ';color:' + XB_C.red + ';font-weight:bold;vertical-align:top;', ''],
  band_amber: [XB_C.amberBg, 'padding:' + XB_S.cell + ';color:' + XB_C.amber + ';font-weight:bold;vertical-align:top;', ''],
  band_navy: [XB_C.tile, 'padding:' + XB_S.cell + ';color:' + XB_C.navy + ';font-weight:bold;vertical-align:top;', ''],
};

function xbEsc(value) {
  return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function xbPick(table, key, fallback) {
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : table[fallback];
}

// The outer frame shared by both tiers: a light page, one card of XB_Z.card width, rows of content.
function xbFrame(title, rows) {
  return '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width,initial-scale=1"><title>' + xbEsc(title) + '</title></head>'
    + '<body style="margin:0;padding:' + XB_S.page + ';background:' + XB_C.page + ';' + XB_FONT + 'color:' + XB_C.body + '">'
    + '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:' + XB_Z.card + ';'
    + 'margin:0 auto;background:' + XB_C.card + ';border:' + XB_Z.hairline + ' solid ' + XB_C.frame + ';border-collapse:collapse">'
    + rows.join('') + '</table></body></html>';
}

function xbRow(style, inner) {
  return '<tr><td style="' + style + '">' + inner + '</td></tr>';
}

function xbBanner(text) {
  return xbRow('padding:' + XB_S.banner + ';background:' + XB_C.amberBg + ';color:' + XB_C.amber + ';font-size:' + XB_F.base
    + ';font-weight:bold', xbEsc(text));
}

function xbFooter(lines) {
  return xbRow('padding:' + XB_S.footer, '<div style="border-top:' + XB_Z.hairline + ' solid ' + XB_C.rule + ';padding-top:'
    + XB_S.footerRule + ';font-size:' + XB_F.tiny + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.faint + '">'
    + lines.map(xbEsc).join('<br>') + '</div>');
}

function xbSmallHeading(text) {
  return '<div style="font-size:' + XB_F.tiny + ';font-weight:bold;color:' + XB_C.muted + ';letter-spacing:' + XB_F.trackHeading
    + ';padding-bottom:' + XB_S.block + '">' + xbEsc(text) + '</div>';
}

function xbBadge(word, tone) {
  const t = xbPick(XB_TONE, tone, 'info');
  return '<span style="display:inline-block;background:' + t[1] + ';color:' + t[2] + ';font-size:' + XB_F.tiny + ';font-weight:bold;'
    + 'letter-spacing:' + XB_F.track + ';padding:' + XB_S.badge + ';border-radius:' + XB_Z.radius + '">' + xbEsc(word) + '</span>';
}

// The highlighted "Next:" box of tier 1.
function xbNextBox(text) {
  return '<div style="background:' + XB_C.next + ';border-left:' + XB_Z.nextBar + ' solid ' + XB_C.navy + ';padding:' + XB_S.nextBox
    + ';margin:' + XB_S.nextMargin + ';font-size:' + XB_F.base + ';color:' + XB_C.body + '"><strong>Next:</strong> ' + xbEsc(text)
    + '</div>';
}

// ---- tier 1: plain lines ---- //

// "6 Dec 2026 14:05 SGT" for an epoch time in ms (Singapore has no daylight saving time).
function xbSgtStamp(ms) {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) throw new Error('bad time');
  const d = new Date(ms + 8 * 60 * 60 * 1000);
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const two = (n) => String(n).padStart(2, '0');
  return d.getUTCDate() + ' ' + months[d.getUTCMonth()] + ' ' + d.getUTCFullYear() + ' ' + two(d.getUTCHours()) + ':'
    + two(d.getUTCMinutes()) + ' SGT';
}

// The shape of one plain line, decided on the raw text before escaping. Shapes:
//   blank, footer (exactly "--"), sub_item ("  - x"), item ("- x"), next ("Next: x"), status ("FAIL x",
//   "OK: x"), heading (an UPPER-CASE label before ":", or a line ending in ":"), label ("Hour: x"), para.
function xbLineShape(line) {
  let m;
  if (line.trim() === '') return { shape: 'blank' };
  if (line === '--') return { shape: 'footer' };
  if ((m = /^ {2,}- (.*\S.*)$/.exec(line))) return { shape: 'sub_item', text: m[1] };
  if ((m = /^- (.*\S.*)$/.exec(line))) return { shape: 'item', text: m[1] };
  if ((m = /^Next: (.*\S.*)$/.exec(line))) return { shape: 'next', text: m[1] };
  if ((m = /^(FAIL|ERROR|STOP|WARN|OK|CLEAN)(?::\s*|\s+)(.*\S.*)$/.exec(line))) {
    return { shape: 'status', word: m[1], text: m[2] };
  }
  if ((m = /^([A-Z][A-Z0-9 &/(),.'+-]*[A-Z0-9)]):(?: (.*))?$/.exec(line)) && (m[1].match(/[A-Z]/g) || []).length >= 3) {
    return { shape: 'heading', text: m[1], rest: (m[2] || '').trim() };
  }
  if (/^\S.*:$/.test(line) && line.length <= 160) return { shape: 'heading', text: line.slice(0, -1), rest: '' };
  if ((m = /^([A-Z][A-Za-z0-9 ]{0,23}): (.*\S.*)$/.exec(line))) return { shape: 'label', label: m[1], text: m[2] };
  return { shape: 'para', text: line.trim() };
}

// opts: { title, badge, tone, meta, banner, lines, headSplit, next }. `lines` is the text body: the first
// non-blank line is the headline and everything after the last "--" line is the footer. With `headSplit`, a
// headline "A: B" shows B as the headline and A as a smaller line under it. With `next` (text), a fixed
// "Next:" box closes the body unless a "Next:" line is already there. HTML only: the text part never
// changes. Returns { html }.
function xbRenderLines(opts) {
  const lines = opts.lines.map((line) => String(line));
  const cut = lines.lastIndexOf('--');
  const body = cut === -1 ? lines : lines.slice(0, cut);
  const foot = cut === -1 ? [] : lines.slice(cut + 1).filter((line) => line.trim() !== '');
  const first = body.findIndex((line) => line.trim() !== '');
  let headline = first === -1 ? '' : body[first].trim();
  let subline = '';
  const split = headline.indexOf(': ');
  if (opts.headSplit && split > 0 && headline.slice(split + 2).trim() !== '') {
    subline = headline.slice(0, split);
    headline = headline.slice(split + 2).trim();
  }
  const rest = first === -1 ? [] : body.slice(first + 1);
  const tone = xbPick(XB_TONE, opts.tone, 'info');
  const rows = [];
  rows.push(xbRow('background:' + tone[0] + ';height:' + XB_Z.toneBar + ';font-size:0;line-height:0', '&nbsp;'));
  if (opts.banner) rows.push(xbBanner(opts.banner));
  rows.push(xbRow('padding:' + XB_S.header, xbBadge(opts.badge, opts.tone)
    + '<span style="font-size:' + XB_F.tiny + ';color:' + XB_C.muted + ';letter-spacing:' + XB_F.track + ';padding-left:'
    + XB_S.meta + '">' + xbEsc(opts.meta) + '</span>'
    + '<div style="font-size:' + XB_F.headline + ';font-weight:bold;line-height:' + XB_F.lineHead + ';color:' + XB_C.ink
    + ';padding-top:' + XB_S.headline + '">' + xbEsc(headline) + '</div>'
    + (subline ? '<div style="font-size:' + XB_F.base + ';color:' + XB_C.grey + ';padding-top:' + XB_S.subline + '">'
      + xbEsc(subline) + '</div>' : '')));
  // Group consecutive lines into blocks: list, labels, statuses; others stand alone.
  let open = null;
  let parts = [];
  let hasNext = false;
  const flush = () => {
    if (!open) return;
    if (open.kind === 'list') {
      parts.push('<ul style="margin:0;padding-left:' + XB_S.listIndent + '">' + open.items.join('') + '</ul>');
    } else {
      parts.push('<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="font-size:' + XB_F.base + ';'
        + 'line-height:' + XB_F.lineList + ';border-collapse:collapse">' + open.items.join('') + '</table>');
    }
    open = null;
  };
  const add = (kind, item) => {
    if (!open || open.kind !== kind) {
      flush();
      open = { kind, items: [] };
    }
    open.items.push(item);
  };
  const section = () => {
    flush();
    if (parts.length) {
      rows.push(xbRow('padding:' + XB_S.section + ';font-size:' + XB_F.body + ';line-height:' + XB_F.lineBody + ';color:'
        + XB_C.body, parts.join('')));
    }
    parts = [];
  };
  for (const line of rest) {
    const s = xbLineShape(line);
    if (s.shape === 'blank') {
      section();
    } else if (s.shape === 'item') {
      add('list', '<li style="padding-bottom:' + XB_S.listItem + '">' + xbEsc(s.text) + '</li>');
    } else if (s.shape === 'sub_item') {
      add('list', '<li style="padding-bottom:' + XB_S.listItem + ';margin-left:' + XB_S.listIndent + ';color:' + XB_C.soft + '">'
        + xbEsc(s.text) + '</li>');
    } else if (s.shape === 'label') {
      add('labels', '<tr><td style="color:' + XB_C.muted + ';padding:' + XB_S.labelCell + ';white-space:nowrap;vertical-align:top">'
        + xbEsc(s.label) + '</td><td style="color:' + XB_C.body + ';padding:' + XB_S.valueCell + '">' + xbEsc(s.text) + '</td></tr>');
    } else if (s.shape === 'status') {
      add('status', '<tr><td style="width:' + XB_Z.statusColumn + ';vertical-align:top;padding:' + XB_S.statusCell + '">'
        + xbBadge(s.word, XB_STATUS[s.word]) + '</td><td style="vertical-align:top;padding:' + XB_S.statusCell + ';color:'
        + XB_C.soft + '">' + xbEsc(s.text) + '</td></tr>');
    } else if (s.shape === 'next') {
      flush();
      hasNext = true;
      parts.push(xbNextBox(s.text));
    } else if (s.shape === 'heading') {
      flush();
      parts.push('<div style="padding-top:' + XB_S.block + '">' + xbSmallHeading(s.text) + '</div>');
      if (s.rest) parts.push('<div style="padding-bottom:' + XB_S.block + '">' + xbEsc(s.rest) + '</div>');
    } else {
      // A paragraph, or a "--" line in the body (only the last "--" starts the footer): shown as written.
      flush();
      parts.push('<div style="padding-bottom:' + XB_S.block + '">' + xbEsc(s.shape === 'footer' ? line.trim() : s.text) + '</div>');
    }
  }
  section();
  if (opts.next && !hasNext) {
    parts.push(xbNextBox(opts.next));
    section();
  }
  if (foot.length) rows.push(xbFooter(foot));
  return { html: xbFrame(opts.title, rows) };
}

// ---- tier 2: report ---- //

function xbKpiTile(kpi) {
  const toneColour = xbPick(XB_CELL_TONE, kpi.tone, 'none');
  const pill = { pos: [XB_C.greenBg, XB_C.green], neg: [XB_C.redBg, XB_C.red], none: [XB_C.rule, XB_C.grey] };
  const p = xbPick(pill, kpi.tone, 'none');
  const hasDelta = typeof kpi.delta === 'string' && kpi.delta !== '';
  let html = '<div style="font-size:' + XB_F.tiny + ';color:' + XB_C.grey + ';font-weight:bold;letter-spacing:' + XB_F.trackLabel
    + '">' + xbEsc(String(kpi.label).toUpperCase()) + '</div>'
    + '<div style="font-size:' + XB_F.title + ';font-weight:bold;color:' + (hasDelta || !toneColour ? XB_C.ink : toneColour)
    + ';padding-top:' + XB_S.tileLine + '">' + xbEsc(kpi.value) + '</div>';
  if (hasDelta) {
    html += '<div style="padding-top:' + XB_S.tileLine + '"><span style="display:inline-block;background:' + p[0] + ';color:' + p[1]
      + ';font-size:' + XB_F.small + ';font-weight:bold;padding:' + XB_S.pill + ';border-radius:' + XB_Z.pillRadius + '">'
      + xbEsc(kpi.delta) + '</span></div>';
  }
  if (typeof kpi.note === 'string' && kpi.note !== '') {
    html += '<div style="font-size:' + XB_F.small + ';color:' + XB_C.grey + ';padding-top:' + XB_S.tileNote + '">'
      + xbEsc(kpi.note) + '</div>';
  }
  return '<td width="50%" style="background:' + XB_C.tile + ';border-radius:' + XB_Z.tileRadius + ';padding:' + XB_S.tile
    + ';vertical-align:top">' + html + '</td>';
}

function xbTableSection(section) {
  const columns = section.columns;
  const head = '<tr>' + columns.map((c) => '<td' + (c.align === 'right' ? ' align="right"' : '') + ' style="background:'
    + XB_C.navy + ';color:' + XB_C.onNavy + ';padding:' + XB_S.headCell + ';font-size:' + XB_F.small
    + ';font-weight:bold;white-space:nowrap">' + xbEsc(c.label) + '</td>').join('') + '</tr>';
  let plain = 0;
  const body = section.rows.map((row) => {
    const styleName = typeof row.style === 'string' ? row.style : 'none';
    const style = xbPick(XB_ROW, styleName, 'none');
    let background = style[0];
    if (styleName === 'none') {
      if (plain % 2 === 1) background = XB_C.zebra;
      plain += 1;
    }
    const tones = Array.isArray(row.tones) ? row.tones : [];
    const cells = row.cells.map((cell, i) => {
      const colour = xbPick(XB_CELL_TONE, tones[i], 'none');
      const right = columns[i] && columns[i].align === 'right';
      let inner = xbEsc(cell);
      if (i === 0) {
        if (typeof row.tag === 'string' && row.tag !== '') {
          inner += ' <span style="color:' + XB_C.tag + ';font-size:' + XB_F.tiny + ';font-weight:normal">' + xbEsc(row.tag) + '</span>';
        }
        if (typeof row.sub === 'string' && row.sub !== '') {
          inner += '<br><span style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';font-weight:normal">' + xbEsc(row.sub)
            + '</span>';
        }
        if (Number.isInteger(row.bar) && row.bar >= 0 && row.bar <= 100) {
          inner += '<div style="background:' + XB_C.rule + ';height:' + XB_Z.shareBar + ';margin-top:' + XB_S.barGap
            + ';width:100%"><div style="background:' + XB_C.navy + ';height:' + XB_Z.shareBar + ';width:' + row.bar + '%"></div></div>';
        }
      }
      return '<td' + (right ? ' align="right"' : '') + ' style="' + style[1] + (i === 0 ? style[2] : 'white-space:nowrap;')
        + (colour ? 'color:' + colour + ';' : '') + '">' + inner + '</td>';
    }).join('');
    return '<tr' + (background ? ' style="background:' + background + '"' : '') + '>' + cells + '</tr>';
  }).join('');
  return '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;'
    + 'font-size:' + XB_F.base + ';line-height:' + XB_F.lineTable + '">' + head + body + '</table>';
}

function xbBulletSection(section) {
  return '<ul style="margin:0;padding-left:' + XB_S.listIndent + ';font-size:' + XB_F.base + ';line-height:' + XB_F.lineList + '">'
    + section.rows.map((row) => {
      const colour = xbPick(XB_CELL_TONE, Array.isArray(row.tones) ? row.tones[0] : 'none', 'none');
      let inner = xbEsc(row.cells[0]);
      if (typeof row.sub === 'string' && row.sub !== '') {
        inner += '<br><span style="font-size:' + XB_F.small + ';color:' + XB_C.muted + '">' + xbEsc(row.sub) + '</span>';
      }
      return '<li style="padding-bottom:' + XB_S.bulletItem + (colour ? ';color:' + colour : '') + '">' + inner + '</li>';
    }).join('') + '</ul>';
}

// The text part of a report: headline, figures, numbered sections, notes, footer.
function xbReportText(report, ctx) {
  const out = [];
  if (ctx.banner) out.push(ctx.banner, '');
  out.push(String(report.title).toUpperCase());
  if (report.period) out.push(report.period);
  out.push('', report.headline);
  if (report.kpis.length) {
    out.push('');
    for (const kpi of report.kpis) {
      const extra = [kpi.delta, kpi.note].filter((v) => typeof v === 'string' && v !== '');
      const label = kpi.label + ' ';
      out.push('  ' + label + '.'.repeat(Math.max(3, 28 - label.length)) + ' ' + kpi.value
        + (extra.length ? ' (' + extra.join('; ') + ')' : ''));
    }
  }
  report.sections.forEach((section, n) => {
    out.push('', (n + 1) + '. ' + String(section.heading).toUpperCase());
    if (section.intro) out.push(section.intro);
    for (const row of section.rows) {
      const style = typeof row.style === 'string' ? row.style : 'none';
      const name = row.cells[0] + (row.tag ? ' [' + row.tag + ']' : '');
      const values = row.cells.slice(1).map((cell, i) => {
        const label = section.columns[i + 1] ? section.columns[i + 1].label : '';
        return cell === '' ? '' : (label ? label + ' ' : '') + cell;
      }).filter((v) => v !== '');
      const line = name + (values.length ? ': ' + values.join(', ') : '');
      if (section.kind === 'bullets' || style === 'none') out.push('- ' + line);
      else if (style === 'item') out.push('  - ' + line);
      else if (style.startsWith('band_')) out.push(line);
      else out.push('  ' + line);
      if (row.sub) out.push('    ' + row.sub);
    }
  });
  if (report.notes.length) {
    out.push('', 'Notes');
    for (const note of report.notes) out.push('- ' + note);
  }
  out.push('', '--', ...ctx.footer);
  return out.join('\n');
}

// ctx: { brand, banner, footer: [lines] }. Returns { html, text }.
function xbRenderReport(report, ctx) {
  const rows = [];
  if (ctx.banner) rows.push(xbBanner(ctx.banner));
  rows.push(xbRow('background:' + XB_C.navy + ';padding:' + XB_S.reportHeader,
    '<div style="font-size:' + XB_F.tiny + ';letter-spacing:' + XB_F.trackBrand + ';color:' + XB_C.brand + ';font-weight:bold">'
    + xbEsc(ctx.brand) + '</div>'
    + '<div style="font-size:' + XB_F.title + ';font-weight:bold;color:' + XB_C.onNavy + ';padding-top:' + XB_S.reportTitle
    + ';line-height:' + XB_F.lineTitle + '">' + xbEsc(report.title) + '</div>'
    + (report.period ? '<div style="font-size:' + XB_F.base + ';color:' + XB_C.bandText + ';padding-top:' + XB_S.reportPeriod + '">'
      + xbEsc(report.period) + '</div>' : '')));
  rows.push(xbRow('padding:' + XB_S.reportHeadline + ';font-size:' + XB_F.lead + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.ink,
    '<strong>' + xbEsc(report.headline) + '</strong>'));
  if (report.kpis.length) {
    const pairs = [];
    for (let i = 0; i < report.kpis.length; i += 2) {
      const pair = report.kpis.slice(i, i + 2).map(xbKpiTile);
      if (pair.length === 1) pair.push('<td width="50%"></td>');
      pairs.push('<tr>' + pair.join('') + '</tr>');
    }
    rows.push(xbRow('padding:' + XB_S.kpiRow, '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
      + 'border="0" style="border-collapse:separate;border-spacing:' + XB_Z.tileGap + '">' + pairs.join('') + '</table>'));
  }
  report.sections.forEach((section, n) => {
    rows.push(xbRow('padding:' + XB_S.sectionHead, '<div style="font-size:' + XB_F.lead + ';font-weight:bold;color:' + XB_C.navy
      + ';border-bottom:' + XB_Z.accent + ' solid ' + XB_C.navy + ';padding-bottom:' + XB_S.sectionRule + '">' + (n + 1) + '. '
      + xbEsc(section.heading) + '</div>'
      + (section.intro ? '<div style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';padding-top:' + XB_S.sectionRule + '">'
        + xbEsc(section.intro) + '</div>' : '')));
    rows.push(xbRow('padding:' + XB_S.sectionBody, section.kind === 'bullets' ? xbBulletSection(section) : xbTableSection(section)));
  });
  if (report.notes.length) {
    rows.push(xbRow('padding:' + XB_S.notesRow, '<div style="background:' + XB_C.note + ';border:' + XB_Z.hairline + ' solid '
      + XB_C.rule + ';border-radius:' + XB_Z.tileRadius + ';padding:' + XB_S.notesBox + ';font-size:' + XB_F.small + ';line-height:'
      + XB_F.lineBody + ';color:' + XB_C.grey + '">'
      + '<strong style="color:' + XB_C.soft + '">Notes</strong><br>'
      + report.notes.map((note) => '&bull; ' + xbEsc(note)).join('<br>') + '</div>'));
  }
  rows.push(xbFooter(ctx.footer));
  return { html: xbFrame(report.title, rows), text: xbReportText(report, ctx) };
}

// ---- MIME ---- //

function xbUtf8(text) {
  const bytes = [];
  for (let i = 0; i < text.length; i += 1) {
    let code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      const low = text.charCodeAt(i + 1);
      if (low >= 0xdc00 && low <= 0xdfff) {
        code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
        i += 1;
      }
    }
    if (code >= 0xd800 && code <= 0xdfff) code = 0xfffd;
    if (code < 0x80) bytes.push(code);
    else if (code < 0x800) bytes.push(0xc0 | (code >> 6), 0x80 | (code & 63));
    else if (code < 0x10000) bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 63), 0x80 | (code & 63));
    else bytes.push(0xf0 | (code >> 18), 0x80 | ((code >> 12) & 63), 0x80 | ((code >> 6) & 63), 0x80 | (code & 63));
  }
  return bytes;
}

function xbBase64(bytes) {
  const abc = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  let out = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const n = (bytes[i] << 16) | ((bytes[i + 1] || 0) << 8) | (bytes[i + 2] || 0);
    out += abc[(n >> 18) & 63] + abc[(n >> 12) & 63]
      + (i + 1 < bytes.length ? abc[(n >> 6) & 63] : '=') + (i + 2 < bytes.length ? abc[n & 63] : '=');
  }
  return out;
}

// RFC 5322 date in UTC, for example "Wed, 02 Dec 2026 06:30:00 +0000".
function xbMailDate(ms) {
  const d = new Date(ms);
  const days = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const two = (n) => String(n).padStart(2, '0');
  return days[d.getUTCDay()] + ', ' + two(d.getUTCDate()) + ' ' + months[d.getUTCMonth()] + ' ' + d.getUTCFullYear() + ' '
    + two(d.getUTCHours()) + ':' + two(d.getUTCMinutes()) + ':' + two(d.getUTCSeconds()) + ' +0000';
}

// m: { to, cc, replyTo, subject, date, text, html }. html '' gives a text-only message. Returns the
// base64url `raw` the Gmail API messages.send call takes. Throws on a header value with CR, LF or a
// non-ASCII address; a non-ASCII subject is RFC 2047 encoded. The boundary starts "=_", which can never
// occur inside base64 bodies.
function xbBuildMime(m) {
  const header = (name, value) => {
    if (typeof value !== 'string' || /[\r\n]/.test(value)) throw new Error('bad header ' + name);
    return value;
  };
  const address = (name, value) => {
    header(name, value);
    if (!/^[\x21-\x7E]*$/.test(value.replace(/, /g, ','))) throw new Error('bad address ' + name);
    return value;
  };
  const subject = header('Subject', m.subject);
  const encodedSubject = /^[\x20-\x7E]*$/.test(subject) ? subject : '=?UTF-8?B?' + xbBase64(xbUtf8(subject)) + '?=';
  const wrap = (text) => xbBase64(xbUtf8(String(text).replace(/\r?\n/g, '\r\n'))).replace(/.{1,76}/g, '$&\r\n');
  const out = ['MIME-Version: 1.0', 'Date: ' + header('Date', m.date), 'To: ' + address('To', m.to)];
  if (m.cc) out.push('Cc: ' + address('Cc', m.cc));
  if (m.replyTo) out.push('Reply-To: ' + address('Reply-To', m.replyTo));
  out.push('Subject: ' + encodedSubject);
  const boundary = '=_xb_alt_0001';
  if (typeof m.html === 'string' && m.html !== '') {
    out.push('Content-Type: multipart/alternative; boundary="' + boundary + '"', '', '--' + boundary,
      'Content-Type: text/plain; charset=UTF-8', 'Content-Transfer-Encoding: base64', '', wrap(m.text) + '--' + boundary,
      'Content-Type: text/html; charset=UTF-8', 'Content-Transfer-Encoding: base64', '', wrap(m.html) + '--' + boundary + '--', '');
  } else {
    out.push('Content-Type: text/plain; charset=UTF-8', 'Content-Transfer-Encoding: base64', '', wrap(m.text));
  }
  return xbBase64(xbUtf8(out.join('\r\n'))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
// ==== END xb_email_render.js block "render" ====

// Exports for the offline tests only; the generator copies the blocks above, never this line.
if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    XB_REPORT, XB_MAX_HTML, XB_TOKENS, xbReportProblem, xbEsc, xbLineShape, xbRenderLines, xbRenderReport, xbReportText,
    xbSgtStamp,
    xbUtf8, xbBase64, xbMailDate, xbBuildMime,
  };
}
