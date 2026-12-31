// The one source of the email renderer shared by the XB automation email senders.
//
// Edit this file only, then run:  python n8n-workflows/scripts/generate_email_render.py
// That copies each block below into the n8n Code nodes listed in the script; a test fails when a copy
// differs from this file (tests/test_xb_email_render.py).
//
// Pure functions: no I/O, no clock, no randomness. Every caller string is HTML-escaped and only ever
// placed in element text, never in an attribute, a URL or a style (one exception: the Hub's own address, XB_BOARD.link). Colours and widths come only from the
// fixed tables below, picked by enum values or the integer `bar`. Plain ASCII only in this file.

// ==== BEGIN xb_email_render.js block "report-check" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// Closed `report` input of a tier 2 (staff report) email. xbReportProblem(report) returns '' when the
// report is valid, otherwise one fixed code:
//   NOTICE_REPORT_TYPE  a value has the wrong type (not an object, array, string, integer or boolean)
//   NOTICE_REPORT_KEYS  an unknown key, or a required key missing
//   NOTICE_REPORT_TEXT  a string is not printable ASCII, too long, or blank where text is required
//   NOTICE_REPORT_LIMIT too many kpis, sections, columns, rows or notes, or over 60,000 characters of JSON
//   NOTICE_REPORT_VALUE an enum, `bar`, `delta` or status word outside its set, or cells that do not fit the columns
// Table-first shape (email tables E1), all optional so older reports stay valid:
//   `status`  one of STATUSES: the header band shows it as a square badge. A report with a status is the
//             table-first shape: at most MAX_NOTES_STATUS notes (shown as small print) and section headings
//             may be blank (no heading row).
//   `next`    one line: the "Next:" box and the text part's "Next:" line.
//   column `badge: true`  every cell of that column is '' or one of BADGES, shown as a square badge.
//   cell tone `warn` (amber).
const XB_REPORT = {
  KEYS: ['headline', 'kpis', 'next', 'notes', 'period', 'sections', 'status', 'title'],
  REQUIRED: ['headline', 'kpis', 'notes', 'period', 'sections', 'title'],
  KPI_KEYS: ['delta', 'label', 'note', 'tone', 'value'],
  KPI_REQUIRED: ['label', 'tone', 'value'],
  SECTION_KEYS: ['columns', 'heading', 'intro', 'kind', 'rows'],
  SECTION_REQUIRED: ['columns', 'heading', 'kind', 'rows'],
  COLUMN_KEYS: ['align', 'badge', 'label'],
  COLUMN_REQUIRED: ['align', 'label'],
  ROW_KEYS: ['bar', 'cells', 'style', 'sub', 'tag', 'tones'],
  ROW_REQUIRED: ['cells'],
  KINDS: ['table', 'bullets'],
  TONES: ['none', 'pos', 'neg'],
  CELL_TONES: ['none', 'pos', 'neg', 'muted', 'warn'],
  STYLES: ['none', 'item', 'muted', 'total', 'band_red', 'band_amber', 'band_navy'],
  ALIGNS: ['left', 'right'],
  STATUSES: ['FAIL', 'WARN', 'OK', 'TO DO', 'INFO'],
  BADGES: ['FAIL', 'WARN', 'OK', 'TO DO', 'INFO', 'CHECK', 'WAITING'],
  MAX_KPIS: 4,
  MAX_SECTIONS: 6,
  MAX_COLUMNS: 6,
  MAX_ROWS: 25,
  MAX_NOTES: 4,
  MAX_NOTES_STATUS: 2,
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
  if (!keysOk(report, XB_REPORT.KEYS, XB_REPORT.REQUIRED)) return 'NOTICE_REPORT_KEYS';
  if (typeof report.title !== 'string' || typeof report.period !== 'string' || typeof report.headline !== 'string'
    || (has(report, 'status') && typeof report.status !== 'string')
    || (has(report, 'next') && typeof report.next !== 'string')) {
    return 'NOTICE_REPORT_TYPE';
  }
  if (!text(report.title, XB_REPORT.MAX_TEXT, true) || !text(report.period, XB_REPORT.MAX_TEXT, false)
    || !text(report.headline, XB_REPORT.MAX_TEXT, true)
    || (has(report, 'next') && !text(report.next, XB_REPORT.MAX_TEXT, true))) return 'NOTICE_REPORT_TEXT';
  const tableFirst = has(report, 'status');
  if (tableFirst && !XB_REPORT.STATUSES.includes(report.status)) return 'NOTICE_REPORT_VALUE';
  if (!Array.isArray(report.kpis) || !Array.isArray(report.sections) || !Array.isArray(report.notes)) {
    return 'NOTICE_REPORT_TYPE';
  }
  if (report.kpis.length > XB_REPORT.MAX_KPIS || report.sections.length < 1
    || report.sections.length > XB_REPORT.MAX_SECTIONS
    || report.notes.length > (tableFirst ? XB_REPORT.MAX_NOTES_STATUS : XB_REPORT.MAX_NOTES)) {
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
    if (!text(section.heading, XB_REPORT.MAX_CELL, !tableFirst)) return 'NOTICE_REPORT_TEXT';
    if (has(section, 'intro') && !text(section.intro, XB_REPORT.MAX_TEXT, true)) return 'NOTICE_REPORT_TEXT';
    if (!XB_REPORT.KINDS.includes(section.kind)) return 'NOTICE_REPORT_VALUE';
    if (!Array.isArray(section.columns) || !Array.isArray(section.rows)) return 'NOTICE_REPORT_TYPE';
    if (section.columns.length > XB_REPORT.MAX_COLUMNS || section.rows.length < 1
      || section.rows.length > XB_REPORT.MAX_ROWS) return 'NOTICE_REPORT_LIMIT';
    // A table has 1-6 columns and every row fills each one; a bullet list has no columns and one cell a row.
    const width = section.kind === 'table' ? section.columns.length : 1;
    if (section.kind === 'table' ? width < 1 : section.columns.length !== 0) return 'NOTICE_REPORT_VALUE';
    for (const column of section.columns) {
      if (!isObject(column)) return 'NOTICE_REPORT_TYPE';
      if (!keysOk(column, XB_REPORT.COLUMN_KEYS, XB_REPORT.COLUMN_REQUIRED)) return 'NOTICE_REPORT_KEYS';
      if (typeof column.label !== 'string' || typeof column.align !== 'string'
        || (has(column, 'badge') && typeof column.badge !== 'boolean')) return 'NOTICE_REPORT_TYPE';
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
      // A badge column holds status words only (or nothing), so a badge can never show free text.
      if (!section.columns.every((column, i) => column.badge !== true || row.cells[i] === ''
        || XB_REPORT.BADGES.includes(row.cells[i]))) return 'NOTICE_REPORT_VALUE';
    }
  }
  return '';
}
// ==== END xb_email_render.js block "report-check" ====

// ==== BEGIN xb_email_render.js block "board-check" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// Closed `board` input: the drawing of the weekly and monthly All channels sales email, the scoreboard. It comes inside
// the `report`, whose tables make the plain text part. Only the two senders of those emails hold this block; every other
// one refuses the key, and so the whole email. Needs the "report-check" block above it.
// A shape names its keys ("?": may be left out) and what stands there: a word of `text`, `whole`, `percent`, `colour`,
// `link`, another shape, or [shape or word, fewest, most] for a list. A chart's shape goes by its kind.
const XB_BOARD = {
  shapes: {
    board: { name: 'label', total: 'total', charts: ['chart', 1, 4], notes: ['line', 1, 6], 'link?': 'link' },
    total: { amount: 'label', change: 'label', against: 'label', 'target?': 'target', 'missing?': 'line' },
    target: { amount: 'label', share: 'percent' },
    'chart targets': { kind: 'label', heading: 'label', rows: ['channel', 1, 6] },
    'chart split': { kind: 'label', heading: 'label', rows: ['slice', 1, 6] },
    'chart columns': { kind: 'label', heading: 'label', key: ['key', 1, 3], rows: ['column', 1, 8] },
    'chart bars': { kind: 'label', heading: 'label', rows: ['bar', 1, 12] },
    channel: { name: 'label', amount: 'label', change: 'label', parts: ['part', 1, 2], 'target?': 'target',
      'missing?': 'line', 'tag?': 'label' },
    part: { colour: 'colour', value: 'whole' },
    slice: { name: 'label', colour: 'colour', value: 'whole', 'share?': 'label' },
    key: { name: 'label', colour: 'colour' },
    column: { name: 'label', figure: 'label', parts: ['whole', 1, 3] },
    bar: { name: 'label', figure: 'label', value: 'whole', colour: 'colour', 'change?': 'label', 'tag?': 'label' },
  },
  text: { label: 60, line: 200 },
  colours: ['mg', 'jbm', 'shopify', 'shopee', 'lazada', 'other', 'all', 'pale'],
  percent: /^(>999%|<-999%|-?[0-9]{1,3}\.[0-9]%)$/,
  // The Hub's own page and nothing else: the one string of a caller that reaches a link.
  link: /^https:\/\/claude\.ai\/[A-Za-z0-9/_-]{1,120}$/,
  most: 1000000000,
};

function xbBoardProblem(value, shape = 'board') {
  const has = (key) => Object.prototype.hasOwnProperty.call(value, key);
  if (Array.isArray(shape)) {
    const [of, fewest, most] = shape;
    if (!Array.isArray(value)) return 'NOTICE_REPORT_TYPE';
    if (value.length < fewest || value.length > most) return 'NOTICE_REPORT_LIMIT';
    return value.map((v) => xbBoardProblem(v, of)).find((problem) => problem !== '') || '';
  }
  if (shape === 'whole') {
    if (typeof value !== 'number') return 'NOTICE_REPORT_TYPE';
    return Number.isInteger(value) && Math.abs(value) <= XB_BOARD.most ? '' : 'NOTICE_REPORT_VALUE';
  }
  if (Object.keys(XB_BOARD.text).includes(shape) || ['percent', 'colour', 'link'].includes(shape)) {
    if (typeof value !== 'string') return 'NOTICE_REPORT_TYPE';
    const most = XB_BOARD.text[shape];
    if (most) return /^[\x20-\x7E]*$/.test(value) && value.length <= most && value.trim() !== '' ? '' : 'NOTICE_REPORT_TEXT';
    return (shape === 'colour' ? XB_BOARD.colours.includes(value) : XB_BOARD[shape].test(value)) ? '' : 'NOTICE_REPORT_VALUE';
  }
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return 'NOTICE_REPORT_TYPE';
  let name = shape;
  if (shape === 'chart') {
    if (!has('kind')) return 'NOTICE_REPORT_KEYS';
    if (typeof value.kind !== 'string') return 'NOTICE_REPORT_TYPE';
    name = 'chart ' + value.kind;
    if (!Object.keys(XB_BOARD.shapes).includes(name)) return 'NOTICE_REPORT_VALUE';
  }
  const keys = Object.entries(XB_BOARD.shapes[name]);
  const plain = (key) => key.replace('?', '');
  if (!Object.keys(value).every((key) => keys.some(([known]) => plain(known) === key))
    || !keys.every(([key]) => key.endsWith('?') || has(key))) return 'NOTICE_REPORT_KEYS';
  for (const [key, of] of keys) {
    const problem = has(plain(key)) ? xbBoardProblem(value[plain(key)], of) : '';
    if (problem !== '') return problem;
  }
  // A target or the reason why there is none, never both.
  if (has('target') && has('missing')) return 'NOTICE_REPORT_VALUE';
  if (name === 'chart columns' && !value.rows.every((row) => row.parts.length === value.key.length)) return 'NOTICE_REPORT_VALUE';
  return '';
}

// xbReportProblem for a report that may also hold a `board`.
function xbNoticeReportProblem(report) {
  if (report === null || typeof report !== 'object' || !Object.prototype.hasOwnProperty.call(report, 'board')) {
    return xbReportProblem(report);
  }
  const { board, ...plain } = report;
  return xbReportProblem(plain) || xbBoardProblem(board);
}
// ==== END xb_email_render.js block "board-check" ====

// ==== BEGIN xb_email_render.js block "brief" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// Caller helper for the common table-first alert: xbBrief(opts) returns a `report` with one What / Status /
// Count / Action table (or the four `columns` labels given). The sender still checks it (xbReportProblem), so
// a bad value is refused there with a fixed code, never sent. Pure: no I/O, no clock.
// opts: { title, status, when, topline, rows: [{ what, status, count, action }], next, small, heading, columns }
//   status  FAIL, WARN, OK, TO DO or INFO (header badge); each row's status is a badge word too (or '')
//   when    the period line ('' lets the ops alert sender show its sent time)
//   count   a string or a number; blank or missing shows '-'
//   small   one small-print line, or a list of at most two
function xbBrief(opts) {
  const labels = Array.isArray(opts.columns) ? opts.columns : ['What', 'Status', 'Count', 'Action'];
  const count = (value) => (value === undefined || value === null || value === '' ? '-'
    : (typeof value === 'number' ? String(value) : value));
  const report = {
    title: opts.title,
    status: opts.status,
    period: opts.when === undefined ? '' : opts.when,
    headline: opts.topline,
    kpis: [],
    sections: [{
      heading: opts.heading === undefined ? '' : opts.heading,
      kind: 'table',
      columns: [{ label: labels[0], align: 'left' }, { label: labels[1], align: 'left', badge: true },
        { label: labels[2], align: 'right' }, { label: labels[3], align: 'left' }],
      rows: opts.rows.map((row) => ({ cells: [row.what, row.status, count(row.count),
        row.action === undefined ? '' : row.action] })),
    }],
    notes: opts.small === undefined || opts.small === '' ? [] : [].concat(opts.small),
  };
  if (opts.next !== undefined && opts.next !== '') report.next = opts.next;
  return report;
}
// ==== END xb_email_render.js block "brief" ====

// ==== BEGIN xb_email_render.js block "subject" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// The subject of every email the two shared senders send: `[ System Name ] What Happened in Plain Words`
// (docs/email_subjects.md). XB Ops Alert Email calls xbOpsSubject, XB Accounts Notice Email calls
// xbNoticeSubject. Codes stay in the email's small print. Whatever text comes in, both return a readable subject
// and never throw: a subject must not stop an alert.
// The one name list: system, notice kind, trial copy source or reserved key -> the name in the bracket.
const XB_NAMES = {
  'AC2-STOCK': 'Stock Export',
  'AC2-ARAP': 'AR/AP Export',
  'AC2-SALES': 'Sales Extract',
  'MEMBER-SYNC': 'Member Sync',
  'MEMBER-POS': 'Member Discounts',
  'XT-TILL': 'XT Till Status',
  'XT-CODES': 'XT Trip Codes',
  'KIT-RETAG': 'Kit Tags',
  ENERGYGRID: 'EnergyGrid',
  COURIER: 'Courier Statements',
  'NET-SALES': 'Marketplace Net Sales',
  'SIMBA-INV': 'SIMBA Bills',
  'TC-NOTICE': 'Town Council Notices',
  'CONSIGN-INV': 'Consignment Check',
  'STOCK-BILLS': 'Stock Bills', // sent under CONSIGN-INV, see XB_KEY_WORDS
  WEBSITE: 'Website Checks',
  'ITEM-IMPORT': 'Item Import',
  'AUTO-SYNC': 'Auto Sync List',
  HEALTH: 'Daily Health',
  heartbeat: 'XB Heartbeat', // apps-script/xb_heartbeat_watch/Code.js looks for this exact subject
  AR_OVERDUE_WEEKLY: 'Accounts',
  AP_DUE: 'Accounts',
  AP_APPROVE: 'AP Approvals',
  AP_POSTED: 'AP Approvals',
  CONSIGN_MATCH: 'Consignment Check',
  CONSIGN_REVIEW: 'Consignment Check',
  SALES_WEEKLY_SHOPIFY: 'Weekly Sales',
  SALES_WEEKLY_MG: 'Weekly Sales',
  SALES_WEEKLY_JBM: 'Weekly Sales',
  SALES_WEEKLY_MARKETPLACE: 'Weekly Sales',
  SALES_WEEKLY_ALL: 'Weekly Sales',
  SALES_MONTHLY_ALL: 'Monthly Sales',
  STOCK_ISSUES_MONTHLY: 'Monthly Stock Issues',
  RESTOCK_WEEKLY: 'Weekly Restock',
  ITEM_IMPORT: 'Item Import',
  SIMBA: 'SIMBA Bills',
  TC: 'Town Council Notices',
  CONSIGN: 'Consignment Check',
};
// An alert without a report: the start of its key -> [the name to use instead of the system's, or ''; the words].
// The first match wins; $1 is the part of the key in brackets. A key that is not here gets the words of its severity,
// so a new code never shows, but "needs a look" says little: give every code of a new alert its words here.
const XB_KEY_WORDS = [
  [/^alert_flood$/, '', 'too many alerts, the rest are held back'],
  [/^sales_weekly_held:/, 'SALES_WEEKLY_ALL', 'email not sent'],
  [/^sales_monthly_held:/, 'SALES_MONTHLY_ALL', 'email not sent'],
  [/^stock_issues_monthly_held:/, 'STOCK_ISSUES_MONTHLY', 'email not sent'],
  [/^restock_weekly_held:/, 'RESTOCK_WEEKLY', 'email not sent'],
  [/^ap_approvals:/, 'AP_APPROVE', 'needs a check'],
  [/^item_import:read:ii_headings/, '', 'sheet not read: a heading is missing or there twice'],
  [/^item_import:read:/, '', 'reading the sheet stopped'],
  [/^item_import:mail:results_old/, '', 'no new result for 45 minutes'],
  [/^item_import:mail:results_/, '', 'result file missing or not readable'],
  [/^item_import:mail:poster_/, '', 'the import has problems'],
  [/^item_import:mail:/, '', 'email not sent'],
  [/^item_import:/, '', 'a run broke off'],
  [/^stock_bills:compare:/, 'STOCK-BILLS', 'hourly check has problems'],
  [/^stock_bills:/, 'STOCK-BILLS', 'finding new bills has problems'],
  [/^year_folder_(\d{4})_folder_missing/, '', 'not filed yet: the $1 folder is missing'],
  [/^year_folder_(\d{4})_folder_twice/, '', 'not filed yet: the $1 folder is there twice'],
  [/^year_folder_(\d{4})_folder_read_only/, '', 'not filed yet: the $1 folder is read-only'],
  [/^year_folder_\d{4}_parent_not_open/, '', 'not filed yet: the main folder cannot be opened'],
  [/^year_folder_/, '', 'not filed yet: the year folder is not ready'],
  [/^(?:run_failed:)?waiting_label_stayed/, '', 'emails handled, but a waiting label was not removed'],
  [/^needs_review/, '', 'a bill needs a check'],
  [/^after_filing_failed/, '', 'bill filed, but a later step failed'],
  [/^no_notice_this_month/, '', 'no notice received this month'],
  [/^run_stopped/, '', 'run stopped'],
  [/^run_failed:gmail_label_failed/, '', 'filed, but the Gmail label failed'],
  [/^run_failed:trial_copy_failed/, '', 'filed, but the trial copy failed'],
  [/^run_failed:approval_row_failed/, '', 'filed, but the approval row failed'],
  [/^(run_failed|consign_|unexpected_error)/, '', 'run failed'],
];
const XB_SEVERITY_WORDS = { ERROR: 'something failed', WARN: 'needs a look', INFO: 'update' };
const XB_SUMMARY_WORDS = { CLEAN: 'daily check OK', WARN: 'daily check needs a look', STOP: 'daily check stopped' };
const XB_CHECK_WORDS = { MATCH: 'matches', MISMATCH: 'does not match, please review', CANNOT_CHECK: 'not checked, please review' };
const XB_TRIAL_WORDS = { FILED: 'filed', REVIEW: 'filed for review', ...XB_CHECK_WORDS };
// Title case: these stay small unless they come first or after a colon; the names in XB_KEEP always stay small.
const XB_SMALL = ['a', 'an', 'and', 'as', 'at', 'but', 'by', 'for', 'from', 'in', 'of', 'on', 'or', 'than', 'the', 'to', 'with'];
const XB_KEEP = ['icebreaker', 'n8n'];
const XB_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const xbFind = (table, key) => (Object.prototype.hasOwnProperty.call(table, key) ? table[key] : '');
// The name of a system or kind; one that is not in the list is made readable (NEW-JOB -> New Job).
const xbName = (id) => xbFind(XB_NAMES, id) || String(id).toLowerCase().split(/[-_ ]+/)
  .map((word) => word.charAt(0).toUpperCase() + word.slice(1)).join(' ');
// A word that already has a capital stays as it is (AR/AP, SQL, S$12,341).
const xbTitleCase = (text) => {
  let first = true;
  return String(text).replace(/_+/g, ' ').trim().split(/ +/).map((word) => {
    const start = first;
    first = word.endsWith(':');
    const [, open, bare] = /^([("']*)(.*)$/.exec(word);
    const plain = bare.replace(/[),.:;]+$/, '');
    if (/[A-Z]/.test(bare) || XB_KEEP.includes(plain) || (!start && XB_SMALL.includes(plain))) return word;
    return open + bare.charAt(0).toUpperCase() + bare.slice(1);
  }).join(' ');
};
const xbSubject = (name, words) => '[ ' + name + ' ] ' + (xbTitleCase(words) || 'Update');
// '2026-12-23' -> '23 Dec 2026'; any other text stays as it is.
const xbDay = (text) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
  return m && XB_MONTHS[Number(m[2]) - 1] ? Number(m[3]) + ' ' + XB_MONTHS[Number(m[2]) - 1] + ' ' + m[1] : text;
};
const xbDated = (words, day) => words + (day ? ', ' + xbDay(day) : '');
// Report titles start with their job ("Stock export: Late ledger changes"); the bracket already says it.
const xbWithoutName = (name, title) => {
  const stem = name.replace(/s$/, '');
  if (title.slice(0, stem.length).toLowerCase() !== stem.toLowerCase()) return title;
  const rest = /^s?:? +(\S.*)$/.exec(title.slice(stem.length));
  return rest ? rest[1] : title;
};
// XB Ops Alert Email. `title` is the report's title, or '' for a request without a report.
function xbOpsSubject({ system, severity, key, short, title }) {
  const name = xbName(system);
  if (key === 'heartbeat') return xbSubject(xbName(key), xbDated('server PC is running', short.replace(/^OK ?/, '')));
  if (title) return xbSubject(name, xbWithoutName(name, title));
  if (key === 'daily_summary') {
    const [word, day] = short.split(' ');
    return xbSubject(name, xbDated(xbFind(XB_SUMMARY_WORDS, word) || 'daily check', day));
  }
  const jobs = key === 'daily_health' && /^(OK|WARN|FAIL) (\d+) jobs (\S+)$/.exec(short);
  if (jobs) {
    const need = Number(jobs[2]) === 1 ? ' job needs a look' : ' jobs need a look';
    return xbSubject(name, xbDated(jobs[1] === 'OK' ? 'all ' + jobs[2] + ' jobs OK' : jobs[2] + need, jobs[3]));
  }
  const [start, other, text] = XB_KEY_WORDS.find(([re]) => re.test(key)) || ['', '', ''];
  const words = text.replace('$1', () => start.exec(key)[1]);
  return xbSubject(other ? xbName(other) : name, words || xbFind(XB_SEVERITY_WORDS, severity) || XB_SEVERITY_WORDS.ERROR);
}
// XB Accounts Notice Email. `test` puts "Test" in the bracket.
function xbNoticeSubject(kind, short, test) {
  const subject = (id, words) => xbSubject(xbName(id) + (test ? ' Test' : ''), words);
  if (kind === 'AR_OVERDUE_WEEKLY') return subject(kind, 'overdue customers, week of ' + xbDay(short));
  if (kind === 'AP_DUE') return subject(kind, xbDated('supplier payments due', short));
  if (kind === 'AP_APPROVE') {
    return subject(kind, short.replace(/^(\d+) waiting/, (all, n) => n + (n === '1' ? ' invoice' : ' invoices')
      + ' waiting for approval').replace(/ no supplier$/, ' with no supplier match'));
  }
  if (kind === 'AP_POSTED') {
    // Only the results there are: "2 posted, 1 held, 0 not posted" -> "2 posted, 1 held".
    return subject(kind, 'posting result: ' + short.split(', ').filter((part) => !part.startsWith('0 ')).join(', '));
  }
  const trial = kind === 'INTAKE_TRIAL' && /^([A-Z]+) ([A-Z_]+) (.+)$/.exec(short);
  if (trial) {
    const [, source, result, month] = trial;
    return subject(source, (xbFind(XB_TRIAL_WORDS, result) || result) + ', ' + month.toLowerCase());
  }
  if (kind === 'CONSIGN_MATCH' || kind === 'CONSIGN_REVIEW') {
    return subject(kind, short.replace(/: ([A-Z_]+)/, (all, result) => ': ' + (xbFind(XB_CHECK_WORDS, result) || result)));
  }
  return subject(kind, short);
}
// ==== END xb_email_render.js block "subject" ====

// ==== BEGIN xb_email_render.js block "design" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// The one look of every automation email, table first: a navy band with the status badge, one bold line, tables, the
// Next box and small print. xbRenderBrief draws a checked report with a `status`; xbRenderAlert draws an email that
// comes as plain lines. Used by both n8n senders and by the heartbeat watch script (apps-script/xb_heartbeat_watch).
// Every caller string passes through xbEsc and lands in element text only.
// Design tokens: every colour, font, size and spacing value the builders below use, in this one place. The
// builders hold no colour, font or px value of their own (tests/test_xb_email_render.py checks this).
// Colours and fonts from the private XB brand guide (Drive). Change them there first.
const XB_TOKENS = {
  colour: {
    navy: '#0f1e3d', ink: '#1c1d1d', body: '#1c1d1d', soft: '#343230', grey: '#6b6661', muted: '#6b6661',
    faint: '#6b6661', tag: '#8c867d', rule: '#e3dfd2', hair: '#e3dfd2', strong: '#8c867d', head: '#f2f2f2',
    tile: '#f6f4ee', zebra: '#f6f4ee', page: '#f6f4ee', frame: '#e3dfd2', card: '#ffffff', onNavy: '#ffffff',
    green: '#1f513f', greenBg: '#e4efe9', red: '#b3261e', redBg: '#fbe4e2', amber: '#8a5300', amberBg: '#fbf0dc',
    note: '#f6f4ee', next: '#f6f4ee', bandText: '#c9d2e3', brand: '#c9d2e3',
  },
  font: {
    family: 'Arial,Helvetica,sans-serif',
    tiny: '11px', small: '12px', base: '13px', body: '14px', lead: '15px', band: '20px',
    title: '22px', lineTitle: '1.25', lineTable: '1.35', lineList: '1.45', lineBody: '1.5',
    trackLabel: '0.4px', track: '0.5px', trackBrand: '1.5px',
  },
  size: {
    card: '960px', shareBar: '4px', hairline: '1px', accent: '2px', nextBar: '3px', tile: '200px', tileGap: '3px',
    detailColumn: '74%',
  },
  space: {
    // shared
    page: '16px 8px', banner: '10px 20px', footer: '16px 20px 18px 20px', footerRule: '10px', badge: '2px 6px',
    listIndent: '18px', nextBox: '9px 12px',
    // report
    reportHeader: '18px 22px 16px 22px', reportTitle: '6px', reportPeriod: '4px', reportHeadline: '18px 22px 4px 22px',
    kpiRow: '12px 16px 4px 16px', tile: '12px 14px', tileLine: '4px', tileNote: '5px', pill: '2px 7px',
    sectionHead: '20px 22px 6px 22px', sectionRule: '5px', sectionBody: '4px 22px 0 22px', headCell: '6px',
    cell: '8px', itemCell: '6px', itemIndent: '20px', barGap: '5px', bulletItem: '4px',
    notesRow: '18px 22px 0 22px', notesBox: '10px 12px',
    // table-first shape: a report with a `status`, or an alert
    bandHeader: '16px 20px 14px 20px', bandStatus: '8px', bandWhen: '8px', topLine: '16px 20px 4px 20px',
    briefHead: '14px 20px 0 20px', briefHeading: '0 0 6px 0', nextRow: '16px 20px 0 20px',
  },
  // How closely a table is set, loosest first: xbFit takes the first that fits the smallest phone (360px, `phone` px
  // inside the card). `word`: a longer word may break. `side`: px left and right in a cell. `font`: the text size.
  // `whole`: headings and cells of a number column stay on one line. The last one lets everything break.
  fit: {
    phone: 292,
    steps: [{ word: 24, side: 8, font: 'base', whole: true }, { word: 16, side: 8, font: 'base', whole: true },
      { word: 16, side: 4, font: 'base', whole: true }, { word: 16, side: 4, font: 'base' },
      { word: 12, side: 4, font: 'base' }, { word: 12, side: 4, font: 'small' }, { word: 12, side: 4, font: 'tiny' },
      { word: 8, side: 4, font: 'tiny' }, { word: 8, side: 2, font: 'tiny' }, { any: true, side: 2, font: 'tiny' }],
  },
  // Tone -> colour names: [badge background, badge text and border].
  tone: {
    error: ['redBg', 'red'], warn: ['amberBg', 'amber'], ok: ['greenBg', 'green'], info: ['head', 'navy'],
  },
  // Ops alert severity -> the status word of an alert without a report.
  severity: { ERROR: 'FAIL', WARN: 'WARN', INFO: 'OK' },
  // Status word -> tone: the header badge and the badge columns.
  status: { FAIL: 'error', WARN: 'warn', CHECK: 'warn', WAITING: 'warn', OK: 'ok', 'TO DO': 'info', INFO: 'info' },
};
const XB_C = XB_TOKENS.colour;
const XB_F = XB_TOKENS.font;
const XB_Z = XB_TOKENS.size;
const XB_S = XB_TOKENS.space;
const XB_FONT = 'font-family:' + XB_F.family + ';';
// Tone -> [badge background, badge text colour].
const XB_TONE = Object.fromEntries(Object.entries(XB_TOKENS.tone).map(([tone, names]) => [tone, names.map((n) => XB_C[n])]));
const XB_STATUS = XB_TOKENS.status;
const XB_CELL_TONE = { none: '', pos: XB_C.green, neg: XB_C.red, muted: XB_C.muted, warn: XB_C.amber };
// Row style -> [row background, space above and below a cell, cell style shared by every cell, first-cell extra style].
const XB_ROW = {
  none: ['', XB_S.cell, 'border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.rule + ';', 'font-weight:bold;'],
  item: ['', XB_S.itemCell, 'border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.hair + ';', 'padding-left:' + XB_S.itemIndent + ';'],
  muted: ['', XB_S.cell, 'color:' + XB_C.grey + ';', 'font-size:' + XB_F.small + ';'],
  total: [XB_C.tile, XB_S.cell, 'border-top:' + XB_Z.accent + ' solid ' + XB_C.navy + ';font-weight:bold;', ''],
  band_red: [XB_C.redBg, XB_S.cell, 'color:' + XB_C.red + ';font-weight:bold;', ''],
  band_amber: [XB_C.amberBg, XB_S.cell, 'color:' + XB_C.amber + ';font-weight:bold;', ''],
  band_navy: [XB_C.tile, XB_S.cell, 'color:' + XB_C.navy + ';font-weight:bold;', ''],
};

function xbEsc(value) {
  return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function xbPick(table, key, fallback) {
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : table[fallback];
}

// Text that a line break must not split (a date, a time, an amount, a bill number), or that must be allowed to split
// because it is longer than a phone column (a link, a file path). Everything else wraps at its spaces.
const XB_SPLIT = 'overflow-wrap:anywhere;word-break:break-word';
const XB_WHOLE = 'overflow-wrap:normal;word-break:normal';
const XB_LOOSE = XB_TOKENS.fit.steps[0];
const XB_FIGURES = [
  '(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) )?\\b\\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*(?: \\d{4})?\\b',
  '\\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \\d{4}\\b', '\\b\\d{1,2}:\\d{2}(?::\\d{2})? SGT\\b',
  '-?(?:\\b(?:SGD|USD|JPY|EUR)|S\\$|\\$) ?-?\\d[\\d,]*(?:\\.\\d+)?',
  '(?<![\\w./:-])(?=[A-Za-z/-]*\\d)[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)+(?![\\w/-]|\\.\\w)'];
// False only while a report over the size limit is drawn again: the figures then have no markup of their own.
let xbKeepFigures = true;
// The runs of a text that need markup. Group 1 or 2: a word that may break. No group: a figure that may not. A bill
// number of up to 16 characters is a figure at every step; a longer code breaks like any long word.
const XB_RUNS = {};
function xbRuns(step) {
  const key = step.word + (xbKeepFigures ? ' figures' : '');
  if (!XB_RUNS[key]) {
    XB_RUNS[key] = new RegExp(['(\\S{' + (Math.max(step.word, 16) + 1) + ',})', ...(xbKeepFigures ? XB_FIGURES : []),
      '([A-Za-z_]{' + (step.word + 1) + ',})'].join('|'), 'g');
  }
  return XB_RUNS[key];
}
function xbText(value, step = XB_LOOSE) {
  if (step.any) return xbEsc(value);
  const text = String(value);
  let html = '';
  let from = 0;
  for (const m of text.matchAll(xbRuns(step))) {
    html += xbEsc(text.slice(from, m.index)) + '<span style="' + (m[1] || m[2] ? XB_SPLIT : 'white-space:nowrap') + '">' + xbEsc(m[0]) + '</span>';
    from = m.index + m[0].length;
  }
  return html + xbEsc(text.slice(from));
}

// How wide a text is for a font size of 1, in the font of the emails: a class of characters counts as its widest member, or nearly.
const XB_WIDTHS = [[/[ijl]/, 0.23], [/[ \u00a0.,:;!/\\[\]|tfI]/, 0.28], [/[-()r'"`{}*]/, 0.36], [/[ckszxyvJ]/, 0.5],
  [/[mMWw%@]/, 0.9], [/[CDGHNOQRU]/, 0.76], [/[A-Z&]/, 0.67]];
function xbWidth(text) {
  return [...String(text)].reduce((sum, c) => sum + (XB_WIDTHS.find(([re]) => re.test(c)) || [0, 0.57])[1], 0);
}

// The widest part of a text that stays on one line at this step.
function xbWidest(text, step) {
  const parts = String(text).replace(xbRuns(step), (run, ...groups) => (groups[0] || groups[1] ? ' ' : run.replace(/ /g, '\u00a0')));
  return Math.max(0, ...parts.split(' ').map(xbWidth));
}

// The step a table is set at: the loosest one whose columns fit a phone beside each other.
function xbFit(section) {
  const { phone, steps } = XB_TOKENS.fit;
  const px = (size) => parseFloat(XB_F[size]);
  const bold = 1.08;
  const width = (step) => section.columns.reduce((sum, c, i) => {
    const number = i > 0 && c.align === 'right' && step.whole;
    const oneLine = step.whole && (c.badge || c.align === 'right');
    let need = (oneLine ? xbWidth(c.label) : xbWidest(c.label, step)) * px(step.font === 'base' ? 'small' : step.font) * bold;
    for (const row of section.rows) {
      const strong = i === 0 || ['total', 'band_red', 'band_amber', 'band_navy'].includes(row.style) ? bold : 1;
      const indent = i === 0 && row.style === 'item' ? parseFloat(XB_S.itemIndent) - step.side : 0;
      for (const cell of [].concat(row.cells[i])) {
        // A badge has padding, a border and spaced letters of its own.
        need = Math.max(need, indent + (c.badge ? xbWidth(cell) * px('tiny') * bold + String(cell).length * px('track') + 14
          : (number ? xbWidth(cell) : xbWidest(cell, step)) * px(step.font) * strong));
      }
      if (i === 0) {
        need = Math.max(need, indent + xbWidest(row.tag || '', step) * px('tiny'), indent + xbWidest(row.sub || '', step) * px('small'));
      }
    }
    return sum + need + 2 * step.side;
  }, 0);
  return steps.find((step) => step.any || width(step) <= phone);
}

// The outer frame: a light page, one card that grows to XB_Z.card and fills a smaller screen, rows of content.
function xbFrame(title, rows) {
  return '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width,initial-scale=1"><title>' + xbEsc(title) + '</title></head>'
    + '<body style="margin:0;padding:' + XB_S.page + ';background:' + XB_C.page + ';' + XB_FONT + 'color:' + XB_C.body + '">'
    + '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:' + XB_Z.card + ';'
    + 'margin:0 auto;background:' + XB_C.card + ';border:' + XB_Z.hairline + ' solid ' + XB_C.frame + ';border-collapse:collapse;' + XB_SPLIT + '">'
    + rows.join('') + '</table></body></html>';
}

function xbRow(style, inner) {
  return '<tr><td style="' + style + '">' + inner + '</td></tr>';
}

function xbBanner(text) {
  return xbRow('padding:' + XB_S.banner + ';background:' + XB_C.amberBg + ';color:' + XB_C.amber + ';font-size:' + XB_F.base
    + ';font-weight:bold', xbText(text));
}

// The small print. Its dates and amounts stay on one line too, but the last line is plain: the inbox check reads it.
function xbFooter(lines) {
  return xbRow('padding:' + XB_S.footer, '<div style="border-top:' + XB_Z.hairline + ' solid ' + XB_C.rule + ';padding-top:'
    + XB_S.footerRule + ';font-size:' + XB_F.tiny + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.faint
    + '">' + lines.map((line, i) => (i < lines.length - 1 ? xbText(line) : xbEsc(line))).join('<br>') + '</div>');
}

// A square status badge: the header band and the badge columns.
function xbBadge(word, tone) {
  const t = xbPick(XB_TONE, tone, 'info');
  return '<span style="display:inline-block;background:' + t[0] + ';color:' + t[1] + ';font-size:' + XB_F.tiny + ';font-weight:bold;'
    + 'letter-spacing:' + XB_F.track + ';padding:' + XB_S.badge + ';border:' + XB_Z.hairline + ' solid ' + t[1] + '">'
    + xbEsc(word) + '</span>';
}

// "6 Dec 2026 14:05 SGT" for an epoch time in ms (Singapore has no daylight saving time).
function xbSgtStamp(ms) {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) throw new Error('bad time');
  const d = new Date(ms + 8 * 60 * 60 * 1000);
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const two = (n) => String(n).padStart(2, '0');
  return d.getUTCDate() + ' ' + months[d.getUTCMonth()] + ' ' + d.getUTCFullYear() + ' ' + two(d.getUTCHours()) + ':'
    + two(d.getUTCMinutes()) + ' SGT';
}

function xbKpiTile(kpi) {
  const toneColour = xbPick(XB_CELL_TONE, kpi.tone, 'none');
  const pill = { pos: [XB_C.greenBg, XB_C.green], neg: [XB_C.redBg, XB_C.red], none: [XB_C.rule, XB_C.grey] };
  const p = xbPick(pill, kpi.tone, 'none');
  const hasDelta = typeof kpi.delta === 'string' && kpi.delta !== '';
  let html = '<div style="font-size:' + XB_F.tiny + ';color:' + XB_C.grey + ';font-weight:bold;letter-spacing:' + XB_F.trackLabel
    + '">' + xbEsc(String(kpi.label).toUpperCase()) + '</div>'
    + '<div style="font-size:' + XB_F.title + ';font-weight:bold;color:' + (hasDelta || !toneColour ? XB_C.ink : toneColour)
    + ';padding-top:' + XB_S.tileLine + '">' + xbText(kpi.value) + '</div>';
  if (hasDelta) {
    html += '<div style="padding-top:' + XB_S.tileLine + '"><span style="display:inline-block;background:' + p[0] + ';color:' + p[1]
      + ';font-size:' + XB_F.small + ';font-weight:bold;padding:' + XB_S.pill + '">' + xbText(kpi.delta) + '</span></div>';
  }
  if (typeof kpi.note === 'string' && kpi.note !== '') {
    html += '<div style="font-size:' + XB_F.small + ';color:' + XB_C.grey + ';padding-top:' + XB_S.tileNote + '">'
      + xbText(kpi.note) + '</div>';
  }
  return '<div style="display:inline-block;vertical-align:top;box-sizing:border-box;min-width:' + XB_Z.tile + ';flex:1 1 '
    + XB_Z.tile + ';margin:' + XB_Z.tileGap + ';background:' + XB_C.tile + ';border:' + XB_Z.hairline + ' solid ' + XB_C.frame
    + ';padding:' + XB_S.tile + '">' + html + '</div>';
}

// The figure tiles: up to four beside each other on a computer, one under the other on a phone. A mail app that does
// not know flex shows them as plain blocks.
function xbKpiRow(kpis) {
  return xbRow('padding:' + XB_S.kpiRow, '<div style="display:flex;flex-wrap:wrap">' + kpis.map(xbKpiTile).join('') + '</div>');
}

// Wrap rule: number columns (right-aligned) and badge columns stay on one line and text columns wrap. A table that is
// too wide for a phone that way is set closer (xbFit), on every screen: an email cannot ask how wide the screen is.
function xbTableSection(section) {
  const columns = section.columns;
  const step = xbFit(section);
  const pad = (space) => 'padding:' + space + ' ' + step.side + 'px;';
  const oneLine = (c) => !!c && (c.badge === true || (c.align === 'right' && step.whole === true));
  const head = '<tr>' + columns.map((c) => '<td' + (c.align === 'right' ? ' align="right"' : '') + ' style="background:'
    + XB_C.head + ';color:' + XB_C.soft + ';' + pad(XB_S.headCell) + 'font-size:' + XB_F[step.font === 'base' ? 'small' : step.font] + ';font-weight:bold;'
    + 'border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.strong + (oneLine(c) && step.whole ? ';white-space:nowrap' : '')
    + (c.wide ? ';width:' + XB_Z.detailColumn : '') + '">'
    + (oneLine(c) && step.whole ? xbEsc(c.label) : xbText(c.label, step)) + '</td>').join('') + '</tr>';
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
      const badge = columns[i] && columns[i].badge === true;
      const fixed = i > 0 && oneLine(columns[i]);
      // An alert's detail cell is a list: one line of the email each.
      let inner = badge && cell !== '' ? xbBadge(cell, xbPick(XB_STATUS, cell, 'INFO'))
        : [].concat(cell).map((line) => (fixed ? xbEsc(line) : xbText(line, step))).join('<br>');
      if (i === 0) {
        if (typeof row.tag === 'string' && row.tag !== '') {
          inner += ' <span style="color:' + XB_C.tag + ';font-size:' + XB_F.tiny + ';font-weight:normal">' + xbText(row.tag, step) + '</span>';
        }
        if (typeof row.sub === 'string' && row.sub !== '') {
          inner += '<br><span style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';font-weight:normal">' + xbText(row.sub, step)
            + '</span>';
        }
        if (Number.isInteger(row.bar) && row.bar >= 0 && row.bar <= 100) {
          inner += '<div style="background:' + XB_C.rule + ';height:' + XB_Z.shareBar + ';margin-top:' + XB_S.barGap
            + ';width:100%"><div style="background:' + XB_C.navy + ';height:' + XB_Z.shareBar + ';width:' + row.bar + '%"></div></div>';
        }
      }
      return '<td' + (right ? ' align="right"' : '') + ' style="' + pad(style[1]) + style[2] + (i === 0 ? style[3] : '')
        + (fixed ? 'white-space:nowrap;' : '') + (colour ? 'color:' + colour + ';' : '') + '">' + inner
        + '</td>';
    }).join('');
    return '<tr valign="top"' + (background ? ' style="background:' + background + '"' : '') + '>' + cells + '</tr>';
  }).join('');
  return '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;'
    + (step.any ? XB_SPLIT : XB_WHOLE) + ';font-size:' + XB_F[step.font] + ';line-height:' + XB_F.lineTable + '">' + head + body + '</table>';
}

function xbBulletSection(section) {
  return '<ul style="margin:0;padding-left:' + XB_S.listIndent + ';font-size:' + XB_F.base + ';line-height:' + XB_F.lineList + '">'
    + section.rows.map((row) => {
      const colour = xbPick(XB_CELL_TONE, Array.isArray(row.tones) ? row.tones[0] : 'none', 'none');
      let inner = xbText(row.cells[0]);
      if (typeof row.sub === 'string' && row.sub !== '') {
        inner += '<br><span style="font-size:' + XB_F.small + ';color:' + XB_C.muted + '">' + xbText(row.sub) + '</span>';
      }
      return '<li style="padding-bottom:' + XB_S.bulletItem + (colour ? ';color:' + colour : '') + '">' + inner + '</li>';
    }).join('') + '</ul>';
}

// The text part of a table-first report: title, status and period, top line, figures, one "a | b | c" line per
// table row under its column labels, Next, then the notes and the footer as small print.
function xbBriefText(report, ctx) {
  const out = [];
  if (ctx.banner) out.push(ctx.banner, '');
  out.push(String(report.title).toUpperCase(), report.status + (report.period ? ' | ' + report.period : ''), '',
    report.headline);
  if (report.kpis.length) {
    out.push('');
    for (const kpi of report.kpis) {
      const extra = [kpi.delta, kpi.note].filter((v) => typeof v === 'string' && v !== '');
      out.push('  ' + kpi.label + ': ' + kpi.value + (extra.length ? ' (' + extra.join('; ') + ')' : ''));
    }
  }
  for (const section of report.sections) {
    out.push('');
    if (section.heading.trim() !== '') out.push(String(section.heading).toUpperCase());
    if (section.intro) out.push(section.intro);
    if (section.kind === 'table') out.push(section.columns.map((c) => c.label).join(' | '));
    for (const row of section.rows) {
      out.push('- ' + row.cells[0] + (row.tag ? ' [' + row.tag + ']' : '')
        + (row.cells.length > 1 ? ' | ' + row.cells.slice(1).join(' | ') : ''));
      if (row.sub) out.push('    ' + row.sub);
    }
  }
  if (report.next) out.push('', 'Next: ' + report.next);
  out.push('', '--', ...report.notes, ...ctx.footer);
  return out.join('\n');
}

// The "Next:" box, shared by both report shapes.
function xbNextRow(text) {
  return xbRow('padding:' + XB_S.nextRow, '<div style="background:' + XB_C.next + ';border-left:' + XB_Z.nextBar + ' solid '
    + XB_C.navy + ';padding:' + XB_S.nextBox + ';font-size:' + XB_F.body + ';color:' + XB_C.body + '"><strong>Next:</strong> '
    + xbText(text) + '</div>');
}

// A table-first report (with a `status`): navy band with the wordmark line, title, status badge and period; the
// top line; figure tiles; tables under plain headings (a blank heading shows none); the Next box; the notes as
// small print above the footer lines. ctx: { brand, banner, footer: [lines], pageTitle (default: the title) }.
// Returns { html, text }.
function xbRenderBrief(report, ctx) {
  const rows = [];
  if (ctx.banner) rows.push(xbBanner(ctx.banner));
  rows.push(xbRow('background:' + XB_C.navy + ';padding:' + XB_S.bandHeader,
    '<div style="font-size:' + XB_F.tiny + ';letter-spacing:' + XB_F.trackBrand + ';color:' + XB_C.brand + ';font-weight:bold">'
    + xbEsc(ctx.brand) + '</div>'
    + '<div style="font-size:' + XB_F.band + ';font-weight:bold;color:' + XB_C.onNavy + ';padding-top:' + XB_S.reportTitle
    + ';line-height:' + XB_F.lineTitle + '">' + xbText(report.title) + '</div>'
    + '<div style="padding-top:' + XB_S.bandStatus + '">' + xbBadge(report.status, xbPick(XB_STATUS, report.status, 'INFO'))
    + (report.period ? '<span style="font-size:' + XB_F.small + ';color:' + XB_C.bandText + ';padding-left:' + XB_S.bandWhen
      + '">' + xbText(report.period) + '</span>' : '') + '</div>'));
  rows.push(xbRow('padding:' + XB_S.topLine + ';font-size:' + XB_F.lead + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.ink,
    '<strong>' + xbText(report.headline) + '</strong>'));
  if (report.kpis.length) rows.push(xbKpiRow(report.kpis));
  for (const section of report.sections) {
    const heading = section.heading.trim() === '' ? '' : '<div style="font-size:' + XB_F.base + ';font-weight:bold;color:'
      + XB_C.soft + ';padding:' + XB_S.briefHeading + '">' + xbText(section.heading) + '</div>';
    const intro = section.intro ? '<div style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';padding:'
      + XB_S.briefHeading + '">' + xbText(section.intro) + '</div>' : '';
    rows.push(xbRow('padding:' + XB_S.briefHead, heading + intro
      + (section.kind === 'bullets' ? xbBulletSection(section) : xbTableSection(section))));
  }
  if (report.next) rows.push(xbNextRow(report.next));
  rows.push(xbFooter([...report.notes, ...ctx.footer]));
  return { html: xbFrame(ctx.pageTitle || report.title, rows), text: xbBriefText(report, ctx) };
}

// ---- an email that comes as plain lines ---- //

// Codes stay in the small print and the reader gets words: NO_PDF_LINK reads "no PDF link". A code is one word made of
// letters and underscores in one case; file names, links, labels, bill numbers and dates never match.
const XB_CODE_RE = /^(?=[^_]*_)(?:[A-Z][A-Z0-9]*(?:[_:][A-Z][A-Z0-9]*)+|[a-z][a-z0-9]*(?:[_:][a-z][a-z0-9]*)+)$/;
const XB_CAPITALS = ['AC2', 'AI', 'AP', 'AR', 'GST', 'ID', 'PDF', 'PI', 'SIMBA', 'SQL', 'URL', 'VM', 'XT'];
const XB_MAX_CODES = 8;
const xbCodeWords = (code) => code.replace(/^(SB|TC)_/, '').toLowerCase().replace(/:/g, ': ').replace(/_/g, ' ')
  .replace(/[a-z0-9]+/g, (word) => (XB_CAPITALS.includes(word.toUpperCase()) ? word.toUpperCase() : word));
// A sentence starts with a capital; a name such as n8n or icebreaker, a path or a link stays as it is.
const xbStart = (text) => (/^(?!icebreaker\b)[a-z]+(?![\w./:-])/.test(text) ? text.charAt(0).toUpperCase() + text.slice(1) : text);

// The parts of the plain lines: { headline, rows: [{ what, detail: [lines] }], next, small: [texts], codes }.
// Line shapes: "CODE: help" (the lines right after it belong to it), "Label: value", "Why:" (names what follows),
// "- item", "Next: x", a runbook or run id (small print), and any other sentence (a "Details" row). A blank line ends a
// row. A long line without an end mark goes on in the next one: callers wrap their sentences. Not so after a folder path
// or a number that ends the line ("with these names: 2027/Bills"): that is a value to copy, and the next line is its own.
function xbAlertParts(opts) {
  const codes = [];
  const words = (text) => xbStart(text.split(' ').map((word) => {
    const [, open, core, close] = /^([("'[]*)(.*?)([)\]"',.;:]*)$/.exec(word);
    if (opts.system && core === opts.system) return open + opts.name + close;
    if ((opts.keep || []).includes(core)) return word;
    const pair = /^([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*)=(.*)$/.exec(core);
    if (pair) return open + pair[1].replace(/_/g, ' ') + '=' + pair[2] + close;
    if (!XB_CODE_RE.test(core)) return word;
    if (!codes.includes(core)) codes.push(core);
    return open + xbCodeWords(core) + close;
  }).join(' '));
  const CODE_LINE = /^([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?: \([^)]*\))?): (.*\S.*)$/;
  const LABEL = /^([A-Z](?:[^:.]|\.(?! )){0,59}): (.*\S.*)$/;
  const labelOf = (text, most = 5) => {
    const m = LABEL.exec(text);
    return m && m[1].replace(/\([^)]*\)/g, ' ').trim().split(/ +/).length <= most ? m : null;
  };
  const isBullet = (line) => /^ *- +\S/.test(line);
  const endsOnValue = (line) => /: (?:[^:]*\/[^:]*|[^:]*\d[^\s:]*)$/.test((CODE_LINE.exec(line) || labelOf(line) || ['', '', line])[2]);
  const lines = [];
  for (const line of opts.lines.map(String)) {
    const last = lines.length ? lines[lines.length - 1] : '';
    const text = line.trim();
    const goesOn = last.length >= 60 && !/[.:!?)]$/.test(last) && !CODE_LINE.test(text) && !labelOf(text) && !/:$/.test(text)
      && !(/^[A-Z]/.test(text) && endsOnValue(last));
    if (text && last && !isBullet(line) && (goesOn || (/^ /.test(line) && !/:$/.test(last)))) lines[lines.length - 1] = last + ' ' + text;
    else lines.push(isBullet(line) ? line.replace(/^( *)- +/, '$1- ').trimEnd() : text);
  }
  const out = { headline: opts.headline || '', rows: [], next: '', small: [], codes };
  let open = null; // the row the next plain line belongs to
  const row = (what, detail, kind) => {
    open = { what, detail: detail === '' ? [] : [detail], kind };
    out.rows.push(open);
  };
  const plain = (text) => {
    if (open === null) row('Details', words(text), 'details');
    else if (open.kind === 'next') out.next += ' ' + words(text);
    else open.detail.push(words(text));
  };
  const one = (text, alone) => {
    const code = CODE_LINE.exec(text);
    // Under a code line only a short label starts a row: "Do nothing at first: x" is still its help.
    const label = code ? null : labelOf(text, open && open.kind === 'code' ? 3 : 5);
    if (code) {
      row(words(code[1]), words(code[2]), 'code');
    } else if (label && /^Next( step)?$/.test(label[1])) {
      out.next = (out.next ? out.next + ' ' : '') + words(label[2]);
      open = { kind: 'next' };
    } else if (label && /^(Code|Execution)$/.test(label[1])) {
      out.small.push(text);
    } else if (label && /^(What to do|More|Help|Runbook)$/.test(label[1]) && /^docs\/\S+\.md/.test(label[2])) {
      out.small.push('Runbook: ' + label[2].replace(/\.$/, ''));
    } else if (label) {
      // A short value loses its full stop: a bill number is copied as it is.
      row(words(label[1]), words(label[2].replace(/^([^.]{1,40})\.$/, '$1')), 'label');
    } else if (/[^:]:$/.test(text)) {
      row(words(text.slice(0, -1)), '', 'heading');
    } else {
      if (open && (open.kind === 'label' || open.listed || (open.kind === 'code' && !alone))) open = null;
      plain(text);
    }
  };
  // "Nothing was changed. What to do: x" is two parts.
  const split = (text) => text.split(/(?<=\.) (?=[A-Z][a-z]+(?: [a-z]+){0,2}: \S)/);
  for (const line of lines) {
    if (line === '') {
      open = null;
    } else if (out.headline === '') {
      const [first, ...rest] = split(line.replace(/^ *- /, ''));
      out.headline = words(first);
      rest.forEach((part) => one(part, false));
    } else if (isBullet(line)) {
      const text = line.replace(/^ *- /, '');
      const label = labelOf(text);
      if (label && !(open && open.kind === 'heading')) row(words(label[1]), words(label[2]), 'label');
      else plain(text);
      open.listed = true; // the sentence after a list is not part of it
    } else {
      const parts = split(line);
      parts.forEach((part) => one(part, parts.length === 1));
    }
  }
  return out;
}

// opts: { subject, status, period, brand, banner, lines, footer: [lines], next, headline, system, keep }. HTML only: the
// sender's text part stays the lines as they came. The title is the subject without its bracket. `headline` is given
// when the lines have none of their own, else it is the first line. `next` shows when the lines have no "Next:". `system`
// is a system code to show by its name (the one in the subject's bracket); `keep` lists words that must be typed exactly.
// Returns { html }.
function xbRenderAlert(opts) {
  const m = /^\[ (.+?) \] (.+)$/.exec(opts.subject);
  const parts = xbAlertParts({ ...opts, name: m ? m[1].replace(/ Test$/, '') : opts.system });
  const extra = parts.codes.length - XB_MAX_CODES;
  const small = (parts.codes.length ? ['Codes: ' + parts.codes.slice(0, XB_MAX_CODES).join(', ')
    + (extra > 0 ? ' and ' + extra + ' more in the plain text of this email' : '')] : []).concat(parts.small);
  const next = xbStart(parts.next || opts.next || '');
  return { html: xbRenderBrief({
    title: m ? m[1] + ': ' + m[2] : opts.subject,
    status: opts.status,
    period: opts.period,
    headline: parts.headline,
    kpis: [],
    sections: parts.rows.length === 0 ? [] : [{ heading: '', kind: 'table',
      columns: [{ label: 'What', align: 'left' }, { label: 'Detail', align: 'left', wide: true }],
      rows: parts.rows.map((r) => ({ cells: [r.what, r.detail] })) }],
    next,
    notes: small.length ? [small.join(' | ')] : [],
  }, { brand: opts.brand, banner: opts.banner, footer: opts.footer, pageTitle: opts.subject }).html };
}
// ==== END xb_email_render.js block "design" ====

// ==== BEGIN xb_email_render.js block "render" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// What the two n8n senders add to the "design" block above it: the numbered report layout, and the
// multipart/alternative MIME message the Gmail API sends. Over XB_MAX_HTML characters the sender drops to the
// text-only message (Gmail clips messages over about 102 KB).
const XB_MAX_HTML = 80000;

// The text part of a report: headline, figures, numbered sections, notes, footer. A table-first report (with a
// `status`) has its own text shape, built from the same model: xbBriefText.
function xbReportText(report, ctx) {
  if (typeof report.status === 'string') return xbBriefText(report, ctx);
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
  if (report.next) out.push('', 'Next: ' + report.next);
  out.push('', '--', ...ctx.footer);
  return out.join('\n');
}

// ctx: { brand, banner, footer: [lines] }. Returns { html, text }. A report with a `status` takes the
// table-first layout (xbRenderBrief); one without keeps the numbered report layout below.
// Over the size limit it is drawn once more without the marks that keep a figure on one line: a full email with a few
// figures broken over two lines is better than no tables at all.
function xbRenderReport(report, ctx) {
  const draw = typeof report.status === 'string' ? xbRenderBrief : xbRenderNumbered;
  const out = draw(report, ctx);
  if (out.html.length <= XB_MAX_HTML) return out;
  xbKeepFigures = false;
  try {
    return draw(report, ctx);
  } finally {
    xbKeepFigures = true;
  }
}

function xbRenderNumbered(report, ctx) {
  const rows = [];
  if (ctx.banner) rows.push(xbBanner(ctx.banner));
  rows.push(xbRow('background:' + XB_C.navy + ';padding:' + XB_S.reportHeader,
    '<div style="font-size:' + XB_F.tiny + ';letter-spacing:' + XB_F.trackBrand + ';color:' + XB_C.brand + ';font-weight:bold">'
    + xbEsc(ctx.brand) + '</div>'
    + '<div style="font-size:' + XB_F.title + ';font-weight:bold;color:' + XB_C.onNavy + ';padding-top:' + XB_S.reportTitle
    + ';line-height:' + XB_F.lineTitle + '">' + xbText(report.title) + '</div>'
    + (report.period ? '<div style="font-size:' + XB_F.base + ';color:' + XB_C.bandText + ';padding-top:' + XB_S.reportPeriod + '">'
      + xbText(report.period) + '</div>' : '')));
  rows.push(xbRow('padding:' + XB_S.reportHeadline + ';font-size:' + XB_F.lead + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.ink,
    '<strong>' + xbText(report.headline) + '</strong>'));
  if (report.kpis.length) rows.push(xbKpiRow(report.kpis));
  report.sections.forEach((section, n) => {
    rows.push(xbRow('padding:' + XB_S.sectionHead, '<div style="font-size:' + XB_F.lead + ';font-weight:bold;color:' + XB_C.navy
      + ';border-bottom:' + XB_Z.accent + ' solid ' + XB_C.navy + ';padding-bottom:' + XB_S.sectionRule + '">' + (n + 1) + '. '
      + xbText(section.heading) + '</div>'
      + (section.intro ? '<div style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';padding-top:' + XB_S.sectionRule + '">'
        + xbText(section.intro) + '</div>' : '')));
    rows.push(xbRow('padding:' + XB_S.sectionBody, section.kind === 'bullets' ? xbBulletSection(section) : xbTableSection(section)));
  });
  if (report.notes.length) {
    rows.push(xbRow('padding:' + XB_S.notesRow, '<div style="background:' + XB_C.note + ';border:' + XB_Z.hairline + ' solid '
      + XB_C.rule + ';padding:' + XB_S.notesBox + ';font-size:' + XB_F.small + ';line-height:' + XB_F.lineBody + ';color:'
      + XB_C.grey + '">'
      + '<strong style="color:' + XB_C.soft + '">Notes</strong><br>'
      + report.notes.map((note) => '&bull; ' + xbText(note)).join('<br>') + '</div>'));
  }
  if (report.next) rows.push(xbNextRow(report.next));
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

// ==== BEGIN xb_email_render.js block "board" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// The scoreboard: how the weekly and monthly All channels sales email looks. xbRenderBoard draws a report with a `board`:
// the total on the navy band against its target, one bar a channel, where the sales came from, the last weeks or months,
// in the monthly one the top brands, a button to the Hub and the small print. Bars are table cells with a background, so
// they need no picture, web font or script. Needs the "design" block above it, whose colours and fonts it uses.
const XB_BOARD_TOKENS = {
  // The channels' colours are the Hub's. `all`: every channel together; `pale`: the months before.
  channel: { mg: '#2c5aa0', jbm: '#4f93e6', shopify: '#0a8f7f', shopee: '#d9661f', lazada: '#94479b', other: '#8c867d',
    all: '#2c5aa0', pale: '#a9bad6' },
  colour: { track: '#e9e5da', navyTrack: '#33456e', button: '#393939' },
  // Share of target from `from` percent -> [the word beside it, badge tone, colour on the navy band], best first.
  state: [{ from: 100, word: 'On target', tone: 'ok', onNavy: '#7fd3a8' }, { from: 90, word: 'Close', tone: 'warn', onNavy: '#f2b84b' },
    { from: -Infinity, word: 'Behind', tone: 'error', onNavy: '#ff8d80' }],
  sign: { up: '&#9650; ', down: '&#9660; ', key: '&#9632;' },
  // A bar against a target ends at `full` percent; the line on it is the target.
  scale: { full: 120 },
  // Numbers are px of a bar's height, a line or a column; `inBar` is the smallest share, in percent, that has room for its figure.
  size: { amount: '46px', amountLine: '1.15', head: '17px', share: '19px', inBar: 14, total: 18, channel: 20, split: 40,
    lying: 22, column: 130, line: 3, gap: 2, nameColumn: 100, figureColumn: 96, nothing: '1px' },
  space: { band: '20px 20px 24px 20px', bandName: '10px', bandBar: '16px', under: '7px', over: '6px', section: '26px 20px 0 20px',
    head: '12px', channel: '18px', lying: '5px', lyingName: '10px', key: '10px', keyItem: '14px', column: '0 3px', columnFigure: '4px',
    button: '14px', noTarget: '3px 8px', facts: '20px 20px 0 20px', between: '8px' },
};
const XB_BZ = XB_BOARD_TOKENS.size;
const XB_BS = XB_BOARD_TOKENS.space;
const XB_BC = { ...XB_BOARD_TOKENS.colour, ...XB_BOARD_TOKENS.channel };
const xbBoardTable = (rows, style = '') => '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
  + 'style="border-collapse:collapse;' + style + '">' + rows + '</table>';
const xbBoardLine = (text) => '<span style="white-space:nowrap">' + text + '</span>';

// One piece of a bar: `share` percent of its row, or that many px when `fixed`. Mail apps need the size as an attribute too.
function xbBoardCell(share, colour, height, fixed, text = '') {
  const width = fixed ? share : share.toFixed(2) + '%';
  return '<td width="' + width + '" height="' + height + '" bgcolor="' + colour + '" align="center" style="background:' + colour
    + ';width:' + width + (fixed ? 'px' : '') + ';height:' + height + 'px;' + (text === '' ? 'font-size:' + XB_BZ.nothing + ';line-height:' + XB_BZ.nothing
      : 'font-size:' + XB_BZ.share + ';line-height:' + height + 'px;font-weight:bold;color:' + XB_C.onNavy) + '">'
    + (text === '' ? '<div style="width:' + (fixed ? width : 1) + 'px">&nbsp;</div>' : text) + '</td>';
}

// "-S$420" and a share below zero have no length; a share over 999% is only known to be past the end.
const xbBoardShare = (share) => (share[0] === '>' ? Infinity : share[0] === '<' ? -Infinity : parseFloat(share));
const xbBoardState = (share) => XB_BOARD_TOKENS.state.find((s) => xbBoardShare(share) >= s.from);

// A share of a target as a bar from zero to `full` percent, with a line at 100. parts: [[colour, value]].
function xbBoardGauge(share, parts, height, track, line) {
  const { full } = XB_BOARD_TOKENS.scale;
  const length = Math.max(0, Math.min(full, xbBoardShare(share)));
  const sum = parts.reduce((all, [, value]) => all + Math.max(0, value), 0);
  const ends = [];
  for (const [colour, value] of parts) {
    const from = ends.length ? ends[ends.length - 1][1] : 0;
    if (sum > 0 && value > 0) ends.push([colour, from + (length * value) / sum]);
  }
  if (length < full) ends.push([track, full]);
  let from = 0;
  let html = '';
  const mark = xbBoardCell(XB_BZ.line, line, height, true);
  const piece = (to, colour) => { html += to > from ? xbBoardCell(((to - from) * 100) / full, colour, height) : ''; from = Math.max(from, to); };
  for (const [colour, to] of ends) {
    if (from < 100 && to >= 100) {
      piece(100, colour);
      html += mark;
    }
    piece(to, colour);
  }
  return xbBoardTable('<tr>' + html + '</tr>');
}

// "+8.1%" with an arrow, "new", or nothing when there is nothing to compare with.
function xbBoardChange(change) {
  if (change === '-') return '';
  const up = /^[+>]/.test(change);
  const down = /^[-<]/.test(change);
  return xbBoardLine((up ? XB_BOARD_TOKENS.sign.up : down ? XB_BOARD_TOKENS.sign.down : '') + xbEsc(change));
}

function xbBoardChip(state) {
  const [background, colour] = XB_TONE[state.tone];
  return '<span style="display:inline-block;white-space:nowrap;background:' + background + ';color:' + colour + ';font-size:' + XB_F.small
    + ';font-weight:bold;padding:' + XB_S.badge + '">' + state.word + '</span>';
}

// Two texts on one line, left and right; the right one goes under it when a phone has no room for both.
const xbBoardPair = (left, right, style) => xbBoardTable('<tr><td style="' + style + '">' + left + '</td><td align="right" style="' + style + '">'
  + right + '</td></tr>');

function xbBoardBand(board, ctx) {
  const { total } = board;
  const small = 'font-size:' + XB_F.lead + ';color:' + XB_C.bandText;
  const change = xbBoardChange(total.change);
  let target = '';
  if (total.target) {
    const state = xbBoardState(total.target.share);
    target = '<div style="padding-top:' + XB_BS.bandBar + '">' + xbBoardGauge(total.target.share, [[state.onNavy, 1]], XB_BZ.total, XB_BC.navyTrack, XB_C.onNavy)
      + '</div>' + xbBoardPair('<strong style="color:' + state.onNavy + '">' + state.word + ': ' + xbBoardLine(xbEsc(total.target.share) + ' of target') + '</strong>',
      xbBoardLine(xbEsc(total.target.amount)), small + ';padding-top:' + XB_BS.under);
  } else if (total.missing) {
    target = '<div style="' + small + ';padding-top:' + XB_BS.bandBar + '">' + xbText(total.missing) + '</div>';
  }
  return xbRow('background:' + XB_C.navy + ';padding:' + XB_BS.band,
    '<div style="font-size:' + XB_F.tiny + ';letter-spacing:' + XB_F.trackBrand + ';color:' + XB_C.brand + ';font-weight:bold">'
    + xbEsc(ctx.brand) + '</div>'
    + '<div style="' + small + ';padding-top:' + XB_BS.bandName + '">' + xbText(board.name) + '</div>'
    + '<div style="font-size:' + XB_BZ.amount + ';line-height:' + XB_BZ.amountLine + ';font-weight:bold;color:' + XB_C.onNavy + '">' + xbEsc(total.amount) + '</div>'
    + (change ? '<div style="' + small + '"><strong style="color:' + XB_C.onNavy + '">' + change + '</strong> on ' + xbEsc(total.against) + '</div>' : '')
    + target);
}

const xbBoardTag = (row) => (row.tag ? ' <span style="white-space:nowrap;font-size:' + XB_F.small + ';font-weight:normal;color:' + XB_C.muted + '">'
  + xbEsc(row.tag) + '</span>' : '');

function xbBoardTargets(rows) {
  return rows.map((row) => {
    const parts = row.parts.map((p) => [XB_BC[p.colour], p.value]);
    const small = 'font-size:' + XB_F.base + ';color:' + XB_C.muted + ';padding-top:' + XB_BS.over;
    const change = xbBoardChange(row.change);
    let bar;
    let under;
    if (row.target) {
      const state = xbBoardState(row.target.share);
      const below = xbBoardShare(row.target.share) < 0;
      bar = xbBoardGauge(row.target.share, parts, XB_BZ.channel, XB_BC.track, XB_C.ink);
      under = xbBoardPair((below ? '' : '<strong style="font-size:' + XB_F.body + ';color:' + XB_C.ink + '">' + xbEsc(row.target.share) + '</strong> &nbsp;')
        + xbBoardChip(state) + (below ? ' &nbsp;' + xbBoardLine('net returns') : ''), (change ? change + ' &nbsp; ' : '') + xbBoardLine('target ' + xbEsc(row.target.amount)), small);
    } else {
      // No target is no bar and no judgement: an empty bar would read as nothing sold.
      bar = '<div style="border:' + XB_Z.hairline + ' dashed ' + XB_C.strong + ';padding:' + XB_BS.noTarget + ';font-size:' + XB_F.small + ';color:'
        + XB_C.muted + '">' + xbText(row.missing || 'No target') + '</div>';
      under = change ? xbBoardPair('', change, small) : '';
    }
    return '<div style="padding-bottom:' + XB_BS.channel + '">' + xbBoardPair('<strong>' + xbEsc(row.name) + '</strong>' + xbBoardTag(row), xbBoardLine(xbEsc(row.amount)),
      'font-size:' + XB_F.lead + ';color:' + XB_C.ink + ';padding-bottom:' + XB_BS.over) + bar + under + '</div>';
  }).join('');
}

const xbBoardKey = (items, order = '') => '<div style="font-size:' + XB_F.base + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.ink + ';padding-top:' + XB_BS.key + '">'
  + (order ? '<span style="white-space:nowrap;color:' + XB_C.muted + '">' + order + ':</span> ' : '') + items.map(([name, colour, extra]) => '<span style="white-space:nowrap;padding-right:' + XB_BS.keyItem + '"><span style="color:' + XB_BC[colour] + ';font-size:'
    + XB_F.lead + '">' + XB_BOARD_TOKENS.sign.key + '</span> ' + xbEsc(name) + (extra ? ' <strong>' + xbEsc(extra) + '</strong>' : '') + '</span>').join(' ') + '</div>';

// One bar in the channels' colours. Every share stands beside its name, so no colour has to be told apart; also in its piece when there is room.
function xbBoardSplit(rows) {
  const sum = rows.reduce((all, row) => all + row.value, 0);
  const part = (row) => (sum > 0 ? (row.value * 100) / sum : 0);
  const inBar = (row) => row.share && part(row) >= XB_BZ.inBar;
  const cells = rows.filter((row) => row.value > 0).map((row, i) => (i ? xbBoardCell(XB_BZ.gap, XB_C.card, XB_BZ.split, true) : '')
    + xbBoardCell(part(row), XB_BC[row.colour], XB_BZ.split, false, inBar(row) ? xbEsc(row.share) : ''));
  return xbBoardTable('<tr>' + cells.join('') + '</tr>') + xbBoardKey(rows.map((row) => [row.name, row.colour, row.share]));
}

// Standing bars, the newest on the right and bold; `key` names the parts from the bottom up.
function xbBoardColumns(chart) {
  const last = chart.rows.length - 1;
  const up = (parts) => parts.reduce((all, v) => all + Math.max(0, v), 0);
  const top = Math.max(1, ...chart.rows.map((row) => up(row.parts)));
  const weight = (i) => (i === last ? 'font-weight:bold;color:' + XB_C.ink : 'color:' + XB_C.muted);
  const bars = chart.rows.map((row, i) => {
    const pieces = row.parts.map((v, n) => [v, XB_BC[chart.key[n].colour]]).filter(([v]) => v > 0).reverse();
    return '<td valign="bottom" align="center" style="padding:' + XB_BS.column + ';border-bottom:' + XB_Z.accent + ' solid ' + XB_C.ink + '"><div style="font-size:'
      + (i === last ? XB_F.body : XB_F.small) + ';' + weight(i) + ';padding-bottom:' + XB_BS.columnFigure + '">' + xbBoardLine(xbEsc(row.figure)) + '</div>'
      + (pieces.length ? xbBoardTable(pieces.map(([v, colour]) => '<tr>' + xbBoardCell(100, colour, Math.max(1, Math.round((XB_BZ.column * v) / top))) + '</tr>')
        .join('<tr>' + xbBoardCell(100, XB_C.card, 1) + '</tr>')) : '') + '</td>';
  }).join('');
  const names = chart.rows.map((row, i) => '<td align="center" valign="top" style="font-size:' + XB_F.small + ';line-height:' + XB_F.lineTitle + ';padding-top:'
    + XB_BS.over + ';' + weight(i) + '">' + xbEsc(row.name).replace(' ', '<br>') + '</td>').join('');
  return xbBoardTable('<tr>' + bars + '</tr><tr>' + names + '</tr>', 'table-layout:fixed') + xbBoardKey(chart.key.map((k) => [k.name, k.colour]), 'From the bottom up');
}

// Lying bars from zero, one a row, with the figure and its change at the end.
function xbBoardBars(rows) {
  const top = Math.max(1, ...rows.map((row) => row.value));
  return xbBoardTable(rows.map((row) => {
    const share = row.value > 0 ? Math.max(1, (row.value * 100) / top) : 0;
    const change = row.change ? xbBoardChange(row.change) : '';
    const pad = 'padding:' + XB_BS.lying + ' 0;';
    return '<tr><td width="' + XB_BZ.nameColumn + '" style="' + pad + 'width:' + XB_BZ.nameColumn + 'px;font-size:' + XB_F.base + ';line-height:'
      + XB_F.lineTitle + ';color:' + XB_C.ink + '">' + xbText(row.name) + xbBoardTag(row) + '</td><td style="' + pad + 'padding-left:' + XB_BS.lyingName + '">'
      + xbBoardTable('<tr>' + (share > 0 ? xbBoardCell(share, XB_BC[row.colour], XB_BZ.lying) : '') + (share < 100 ? xbBoardCell(100 - share, XB_BC.track, XB_BZ.lying) : '') + '</tr>')
      + '</td><td width="' + XB_BZ.figureColumn + '" align="right" style="' + pad + 'width:' + XB_BZ.figureColumn + 'px;white-space:nowrap;font-size:' + XB_F.body + ';line-height:'
      + XB_F.lineTitle + ';color:' + XB_C.ink + '"><strong>' + xbEsc(row.figure) + '</strong>' + (change ? '<br><span style="font-size:' + XB_F.small + ';color:'
      + XB_C.muted + '">' + change + '</span>' : '') + '</td></tr>';
  }).join(''), 'table-layout:fixed');
}

const XB_BOARD_DRAW = { targets: (chart) => xbBoardTargets(chart.rows), split: (chart) => xbBoardSplit(chart.rows), columns: xbBoardColumns,
  bars: (chart) => xbBoardBars(chart.rows) };

// ctx: { brand, banner, footer: [lines] }. Returns { html, text }: the text part is made from the tables of the report and
// keeps every figure. The first note is the small print; the others are facts the reader would miss, so they are read size.
function xbRenderBoard(report, ctx) {
  const { board, ...plain } = report;
  const words = 'See the details in the Hub';
  const [basis, ...facts] = board.notes;
  const rows = (ctx.banner ? [xbBanner(ctx.banner)] : []).concat(xbBoardBand(board, ctx));
  for (const chart of board.charts) {
    rows.push(xbRow('padding:' + XB_BS.section, '<div style="font-size:' + XB_BZ.head + ';font-weight:bold;color:' + XB_C.ink + ';padding-bottom:' + XB_BS.head + '">'
      + xbEsc(chart.heading) + '</div>' + XB_BOARD_DRAW[chart.kind](chart)));
  }
  if (facts.length) {
    rows.push(xbRow('padding:' + XB_BS.facts + ';font-size:' + XB_F.base + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.ink,
      facts.map((fact) => '<div style="padding-bottom:' + XB_BS.between + '">' + xbText(fact) + '</div>').join('')));
  }
  if (board.link) {
    // The check let only the Hub's own address through (XB_BOARD.link).
    rows.push(xbRow('padding:' + XB_BS.section, xbBoardTable('<tr><td align="center" bgcolor="' + XB_BC.button + '" style="background:' + XB_BC.button + '"><a href="'
      + xbEsc(board.link) + '" style="display:block;padding:' + XB_BS.button + ';font-size:' + XB_F.lead + ';font-weight:bold;color:' + XB_C.onNavy
      + ';text-decoration:none">' + words + '</a></td></tr>')));
  }
  rows.push(xbFooter([basis, ...ctx.footer]));
  return { html: xbFrame(report.title, rows),
    text: xbBriefText(plain, { ...ctx, footer: [...(board.link ? [words + ': ' + board.link] : []), ...ctx.footer] }) };
}
// ==== END xb_email_render.js block "board" ====

// Exports for the offline tests only; the generator copies the blocks above, never this line.
if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    XB_REPORT, XB_BOARD, XB_MAX_HTML, XB_TOKENS, XB_BOARD_TOKENS, XB_NAMES, xbReportProblem, xbBoardProblem, xbNoticeReportProblem, xbRenderBoard, xbBrief, xbOpsSubject, xbNoticeSubject, xbEsc, xbRenderAlert, xbRenderReport,
    xbReportText, xbSgtStamp,
    xbUtf8, xbBase64, xbMailDate, xbBuildMime,
  };
}
