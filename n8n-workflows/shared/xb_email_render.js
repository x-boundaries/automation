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
  MAX_COLUMNS: 4,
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
    // A table has 1-4 columns and every row fills each one; a bullet list has no columns and one cell a row.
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
  SIMBA: 'SIMBA Bills',
  TC: 'Town Council Notices',
  CONSIGN: 'Consignment Check',
};
// An alert without a report: the start of its key -> [the name to use instead of the system's, or ''; the words].
// The first match wins. A key that is not here gets the words of its severity, so a new code never shows.
const XB_KEY_WORDS = [
  [/^alert_flood$/, '', 'too many alerts, the rest are held back'],
  [/^sales_weekly_held:/, 'SALES_WEEKLY_ALL', 'email not sent'],
  [/^sales_monthly_held:/, 'SALES_MONTHLY_ALL', 'email not sent'],
  [/^stock_issues_monthly_held:/, 'STOCK_ISSUES_MONTHLY', 'email not sent'],
  [/^restock_weekly_held:/, 'RESTOCK_WEEKLY', 'email not sent'],
  [/^ap_approvals:/, 'AP_APPROVE', 'needs a check'],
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
  const [, other, words] = XB_KEY_WORDS.find(([re]) => re.test(key)) || ['', '', ''];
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

// ==== BEGIN xb_email_render.js block "render" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// Email rendering for the XB automation senders: a tier 1 alert or notice built from plain lines, a tier 2
// report built from a checked `report`, and the multipart/alternative MIME message the Gmail API sends.
// Every caller string passes through xbEsc and lands in element text only. Over XB_MAX_HTML characters the
// sender drops to the text-only message (Gmail clips messages over about 102 KB).
const XB_MAX_HTML = 80000;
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
    tiny: '11px', small: '12px', base: '13px', body: '14px', lead: '15px', headline: '19px', band: '20px',
    title: '22px', lineTitle: '1.25', lineHead: '1.3', lineTable: '1.35', lineList: '1.45', lineBody: '1.5',
    trackLabel: '0.4px', track: '0.5px', trackHeading: '0.6px', trackBrand: '1.5px',
  },
  size: {
    card: '640px', toneBar: '6px', shareBar: '4px', statusColumn: '56px', hairline: '1px', accent: '2px',
    nextBar: '3px', tileGap: '6px',
  },
  space: {
    // tier 1 and shared
    page: '16px 8px', banner: '10px 20px', header: '18px 20px 6px 20px', section: '10px 20px 0 20px',
    footer: '16px 20px 18px 20px', footerRule: '10px', meta: '6px', headline: '10px', subline: '2px', badge: '2px 6px',
    block: '4px', listIndent: '18px', listItem: '3px', labelCell: '2px 14px 2px 0', valueCell: '2px 0',
    statusCell: '4px 0', nextBox: '9px 12px', nextMargin: '6px 0',
    // tier 2 report
    reportHeader: '18px 22px 16px 22px', reportTitle: '6px', reportPeriod: '4px', reportHeadline: '18px 22px 4px 22px',
    kpiRow: '12px 16px 4px 16px', tile: '12px 14px', tileLine: '4px', tileNote: '5px', pill: '2px 7px',
    sectionHead: '20px 22px 6px 22px', sectionRule: '5px', sectionBody: '4px 22px 0 22px', headCell: '6px 8px',
    cell: '8px', itemCell: '6px 8px', itemIndent: '20px', barGap: '5px', bulletItem: '4px',
    notesRow: '18px 22px 0 22px', notesBox: '10px 12px',
    // tier 2, table-first shape (a report with a `status`)
    bandHeader: '16px 20px 14px 20px', bandStatus: '8px', bandWhen: '8px', topLine: '16px 20px 4px 20px',
    briefHead: '14px 20px 0 20px', briefHeading: '0 0 6px 0', nextRow: '16px 20px 0 20px',
  },
  // Tone -> colour names: [bar, badge background, badge text and border].
  tone: {
    error: ['red', 'redBg', 'red'], warn: ['amber', 'amberBg', 'amber'], ok: ['green', 'greenBg', 'green'],
    info: ['navy', 'head', 'navy'], test: ['amber', 'amberBg', 'amber'],
  },
  // Ops alert severity -> tone: ERROR red, WARN amber, INFO green.
  severity: { ERROR: 'error', WARN: 'warn', INFO: 'ok' },
  // Status word -> tone: the tier 1 status rows, the table-first header badge and report badge columns.
  status: {
    FAIL: 'error', ERROR: 'error', STOP: 'error', WARN: 'warn', CHECK: 'warn', WAITING: 'warn', OK: 'ok', CLEAN: 'ok',
    'TO DO': 'info', INFO: 'info',
  },
};
const XB_C = XB_TOKENS.colour;
const XB_F = XB_TOKENS.font;
const XB_Z = XB_TOKENS.size;
const XB_S = XB_TOKENS.space;
const XB_FONT = 'font-family:' + XB_F.family + ';';
// Tone -> [bar colour, badge background, badge text colour].
const XB_TONE = Object.fromEntries(Object.entries(XB_TOKENS.tone).map(([tone, names]) => [tone, names.map((n) => XB_C[n])]));
const XB_STATUS = XB_TOKENS.status;
const XB_CELL_TONE = { none: '', pos: XB_C.green, neg: XB_C.red, muted: XB_C.muted, warn: XB_C.amber };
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

// A square status badge: tier 1 (header and status rows) and the table-first report (header band, badge columns).
function xbBadge(word, tone) {
  const t = xbPick(XB_TONE, tone, 'info');
  return '<span style="display:inline-block;background:' + t[1] + ';color:' + t[2] + ';font-size:' + XB_F.tiny + ';font-weight:bold;'
    + 'letter-spacing:' + XB_F.track + ';padding:' + XB_S.badge + ';border:' + XB_Z.hairline + ' solid ' + t[2] + '">'
    + xbEsc(word) + '</span>';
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
      + ';font-size:' + XB_F.small + ';font-weight:bold;padding:' + XB_S.pill + '">' + xbEsc(kpi.delta) + '</span></div>';
  }
  if (typeof kpi.note === 'string' && kpi.note !== '') {
    html += '<div style="font-size:' + XB_F.small + ';color:' + XB_C.grey + ';padding-top:' + XB_S.tileNote + '">'
      + xbEsc(kpi.note) + '</div>';
  }
  return '<td width="50%" style="background:' + XB_C.tile + ';border:' + XB_Z.hairline + ' solid ' + XB_C.frame + ';padding:'
    + XB_S.tile + ';vertical-align:top">' + html + '</td>';
}

// Wrap rule: only number columns (right-aligned) and badge columns stay on one line; text columns wrap, so a
// table fits a phone screen.
function xbTableSection(section) {
  const columns = section.columns;
  const oneLine = (c) => !!c && (c.align === 'right' || c.badge === true);
  const head = '<tr>' + columns.map((c) => '<td' + (c.align === 'right' ? ' align="right"' : '') + ' style="background:'
    + XB_C.head + ';color:' + XB_C.soft + ';padding:' + XB_S.headCell + ';font-size:' + XB_F.small + ';font-weight:bold;'
    + 'border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.strong + (oneLine(c) ? ';white-space:nowrap' : '') + '">'
    + xbEsc(c.label) + '</td>').join('') + '</tr>';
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
      let inner = badge && cell !== '' ? xbBadge(cell, xbPick(XB_STATUS, cell, 'INFO')) : xbEsc(cell);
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
      return '<td' + (right ? ' align="right"' : '') + ' style="' + style[1] + (i === 0 ? style[2] : '')
        + (i > 0 && oneLine(columns[i]) ? 'white-space:nowrap;' : '') + (colour ? 'color:' + colour + ';' : '') + '">' + inner
        + '</td>';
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
    + xbEsc(text) + '</div>');
}

// A table-first report (with a `status`): navy band with the wordmark line, title, status badge and period; the
// top line; figure tiles; tables under plain headings (a blank heading shows none); the Next box; the notes as
// small print above the footer lines. Returns { html, text }.
function xbRenderBrief(report, ctx) {
  const rows = [];
  if (ctx.banner) rows.push(xbBanner(ctx.banner));
  rows.push(xbRow('background:' + XB_C.navy + ';padding:' + XB_S.bandHeader,
    '<div style="font-size:' + XB_F.tiny + ';letter-spacing:' + XB_F.trackBrand + ';color:' + XB_C.brand + ';font-weight:bold">'
    + xbEsc(ctx.brand) + '</div>'
    + '<div style="font-size:' + XB_F.band + ';font-weight:bold;color:' + XB_C.onNavy + ';padding-top:' + XB_S.reportTitle
    + ';line-height:' + XB_F.lineTitle + '">' + xbEsc(report.title) + '</div>'
    + '<div style="padding-top:' + XB_S.bandStatus + '">' + xbBadge(report.status, xbPick(XB_STATUS, report.status, 'INFO'))
    + (report.period ? '<span style="font-size:' + XB_F.small + ';color:' + XB_C.bandText + ';padding-left:' + XB_S.bandWhen
      + '">' + xbEsc(report.period) + '</span>' : '') + '</div>'));
  rows.push(xbRow('padding:' + XB_S.topLine + ';font-size:' + XB_F.lead + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.ink,
    '<strong>' + xbEsc(report.headline) + '</strong>'));
  if (report.kpis.length) rows.push(xbKpiRow(report.kpis));
  for (const section of report.sections) {
    const heading = section.heading.trim() === '' ? '' : '<div style="font-size:' + XB_F.base + ';font-weight:bold;color:'
      + XB_C.soft + ';padding:' + XB_S.briefHeading + '">' + xbEsc(section.heading) + '</div>';
    const intro = section.intro ? '<div style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';padding:'
      + XB_S.briefHeading + '">' + xbEsc(section.intro) + '</div>' : '';
    rows.push(xbRow('padding:' + XB_S.briefHead, heading + intro
      + (section.kind === 'bullets' ? xbBulletSection(section) : xbTableSection(section))));
  }
  if (report.next) rows.push(xbNextRow(report.next));
  rows.push(xbFooter([...report.notes, ...ctx.footer]));
  return { html: xbFrame(report.title, rows), text: xbBriefText(report, ctx) };
}

function xbKpiRow(kpis) {
  const pairs = [];
  for (let i = 0; i < kpis.length; i += 2) {
    const pair = kpis.slice(i, i + 2).map(xbKpiTile);
    if (pair.length === 1) pair.push('<td width="50%"></td>');
    pairs.push('<tr>' + pair.join('') + '</tr>');
  }
  return xbRow('padding:' + XB_S.kpiRow, '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
    + 'border="0" style="border-collapse:separate;border-spacing:' + XB_Z.tileGap + '">' + pairs.join('') + '</table>');
}

// ctx: { brand, banner, footer: [lines] }. Returns { html, text }. A report with a `status` takes the
// table-first layout (xbRenderBrief); one without keeps the numbered report layout below.
function xbRenderReport(report, ctx) {
  if (typeof report.status === 'string') return xbRenderBrief(report, ctx);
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
  if (report.kpis.length) rows.push(xbKpiRow(report.kpis));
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
      + XB_C.rule + ';padding:' + XB_S.notesBox + ';font-size:' + XB_F.small + ';line-height:' + XB_F.lineBody + ';color:'
      + XB_C.grey + '">'
      + '<strong style="color:' + XB_C.soft + '">Notes</strong><br>'
      + report.notes.map((note) => '&bull; ' + xbEsc(note)).join('<br>') + '</div>'));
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

// Exports for the offline tests only; the generator copies the blocks above, never this line.
if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    XB_REPORT, XB_MAX_HTML, XB_TOKENS, XB_NAMES, xbReportProblem, xbBrief, xbOpsSubject, xbNoticeSubject, xbEsc, xbLineShape, xbRenderLines, xbRenderReport,
    xbReportText, xbSgtStamp,
    xbUtf8, xbBase64, xbMailDate, xbBuildMime,
  };
}
