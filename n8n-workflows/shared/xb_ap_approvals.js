// Shared code of the AP approval workflows (#117 G1-AP1): reading the `AP approvals` Sheet by header name,
// SHA-256 and the canonical JSON the AutoCount AP poster checks (autocount-ap-poster/README.md, "The file
// contract"). Source of truth: this file. `python n8n-workflows/scripts/generate_ap_approvals_code.py` copies
// each block into the Code nodes listed in that script; a test fails if a copy differs. Edit here, never the node.
// Offline helpers only: no network, no secret, no business data.

// ==== BEGIN xb_ap_approvals.js block "sheet" (generated: edit n8n-workflows/shared/xb_ap_approvals.js, then run n8n-workflows/scripts/generate_ap_approvals_code.py) ====
// The `AP approvals` Sheet: one row per checked invoice. Columns are found by their header name in row 1, so a
// moved column still works; a missing or doubled header stops the run (AP_SHEET_COLUMNS). Rows are matched by
// row_id, never by position. approve and undo are the only cells people tick; the last four are automation-only.
const AP_HEADERS = ['row_id', 'supplier', 'invoice_no', 'invoice_date', 'due_date', 'total', 'check_result', 'pdf_link',
  'check_note_link', 'approve', 'undo', 'status', 'status_at', 'ac2_doc_no', 'note'];
const AP_AUTOMATION_COLUMNS = ['status', 'status_at', 'ac2_doc_no', 'note'];
const AP_STATUSES = ['WAITING', 'APPROVED', 'UNDO_REQUESTED', 'DRY_RUN', 'HELD', 'POSTED', 'CANCELLED'];
const AP_ROW_ID_RE = /^[a-z0-9][a-z0-9_-]{7,63}$/;
const AP_MAX_ROWS = 2000;
// A HELD row's note starts 'Held (<codes>)' when the poster tries the approval again on every run (its result says
// retry "auto"), or 'Not posted (<codes>)' when AutoCount or the bridge refused it and only a new tick tries again
// (retry "new_tick"). Sync writes these notes; Sync (to offer a row for a new tick) and Daily Notices read them.
const AP_NOTE_HELD = 'Held (';
const AP_NOTE_NOT_POSTED = 'Not posted (';
// { retry: 'auto' or 'new_tick', codes } of a HELD row's note, or null when it starts with neither (edited by hand).
function apHeldNote(note) {
  const m = /^(Held|Not posted) \(([a-z0-9_]{1,64}(?:,[a-z0-9_]{1,64}){0,19})\)/.exec(String(note));
  return m ? { retry: m[1] === 'Held' ? 'auto' : 'new_tick', codes: m[2] } : null;
}
// A1 column letter of a 0-based column index (0 -> A, 25 -> Z, 26 -> AA).
function apColumnLetter(index) {
  let n = index + 1;
  let letters = '';
  while (n > 0) {
    const m = (n - 1) % 26;
    letters = String.fromCharCode(65 + m) + letters;
    n = Math.floor((n - 1) / 26);
  }
  return letters;
}
// The Sheets API range of the approval tab, quoted for any tab name.
function apTabRange(tab, cells) {
  return "'" + String(tab).replace(/'/g, "''") + "'!" + cells;
}
// values: the `values` array of a Sheets values.get answer (rows of cells, row 1 = headers), read with
// valueRenderOption UNFORMATTED_VALUE, so a ticked checkbox is the boolean true. Only true counts as ticked.
function apReadSheet(values) {
  if (!Array.isArray(values) || values.length === 0 || !Array.isArray(values[0])) {
    throw new Error('AP_SHEET_COLUMNS: no header row');
  }
  const header = values[0].map((h) => String(h === undefined || h === null ? '' : h).trim());
  const col = {};
  for (const name of AP_HEADERS) {
    const at = header.indexOf(name);
    if (at < 0 || header.indexOf(name, at + 1) >= 0) throw new Error('AP_SHEET_COLUMNS: ' + name);
    col[name] = at;
  }
  if (values.length - 1 > AP_MAX_ROWS) throw new Error('AP_SHEET_TOO_LONG');
  const rows = [];
  const invalid = [];
  values.slice(1).forEach((cells, index) => {
    const get = (name) => {
      const value = Array.isArray(cells) ? cells[col[name]] : undefined;
      return value === undefined || value === null ? '' : value;
    };
    const rowId = String(get('row_id')).trim();
    if (rowId === '') return;
    if (!AP_ROW_ID_RE.test(rowId)) { invalid.push(index + 2); return; }
    const row = { row_number: index + 2 };
    for (const name of AP_HEADERS) row[name] = typeof get(name) === 'string' ? get(name).trim() : get(name);
    row.row_id = rowId;
    row.approve = get('approve') === true;
    row.undo = get('undo') === true;
    row.status = String(get('status')).trim();
    row.status_at = String(get('status_at')).trim();
    row.ac2_doc_no = String(get('ac2_doc_no')).trim();
    row.note = String(get('note')).trim();
    rows.push(row);
  });
  const counts = {};
  rows.forEach((r) => { counts[r.row_id] = (counts[r.row_id] || 0) + 1; });
  const duplicates = Object.keys(counts).filter((id) => counts[id] > 1).sort();
  return { col, rows, invalid, duplicates, letter: (name) => apColumnLetter(col[name]) };
}
// ==== END xb_ap_approvals.js block "sheet" ====

// ==== BEGIN xb_ap_approvals.js block "hash" (generated: edit n8n-workflows/shared/xb_ap_approvals.js, then run n8n-workflows/scripts/generate_ap_approvals_code.py) ====
// SHA-256 in plain JavaScript (n8n Code nodes have no crypto module), and the canonical JSON of the AP poster's
// file contract: keys sorted at every level, no whitespace, UTF-8. Every string the approval files carry is
// printable ASCII, so this equals Python's json.dumps(sort_keys=True, separators=(',', ':'), ensure_ascii=False).
function apSha256Hex(bytes) {
  const K = [0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786,
    0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb,
    0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f,
    0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2];
  const h = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const length = bytes.length;
  const padded = new Uint8Array(Math.ceil((length + 9) / 64) * 64);
  padded.set(bytes);
  padded[length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(padded.length - 8, Math.floor(length / 0x20000000));
  view.setUint32(padded.length - 4, (length * 8) >>> 0);
  const w = new Uint32Array(64);
  const rotr = (x, n) => (x >>> n) | (x << (32 - n));
  for (let offset = 0; offset < padded.length; offset += 64) {
    for (let i = 0; i < 16; i += 1) w[i] = view.getUint32(offset + i * 4);
    for (let i = 16; i < 64; i += 1) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i += 1) {
      const t1 = (hh + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
      const t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    [a, b, c, d, e, f, g, hh].forEach((value, i) => { h[i] = (h[i] + value) >>> 0; });
  }
  return h.map((value) => value.toString(16).padStart(8, '0')).join('');
}
const apSha256Text = (text) => apSha256Hex(Buffer.from(String(text), 'utf8'));
function apCanonical(value) {
  if (value === null || typeof value === 'boolean') return JSON.stringify(value);
  if (typeof value === 'string') return JSON.stringify(value);
  if (Array.isArray(value)) return '[' + value.map(apCanonical).join(',') + ']';
  if (typeof value === 'object') {
    return '{' + Object.keys(value).sort().map((key) => JSON.stringify(key) + ':' + apCanonical(value[key])).join(',') + '}';
  }
  throw new Error('AP_CANONICAL_TYPE: ' + typeof value);
}
// Now in Singapore time, whole seconds, as ISO 8601 with +08:00 (the file contract wants a time zone).
const apNowSgt = (ms) => new Date((ms === undefined ? Date.now() : ms) + 8 * 3600 * 1000).toISOString().slice(0, 19) + '+08:00';
// ==== END xb_ap_approvals.js block "hash" ====

// ==== BEGIN xb_ap_approvals.js block "notice" (generated: edit n8n-workflows/shared/xb_ap_approvals.js, then run n8n-workflows/scripts/generate_ap_approvals_code.py) ====
// The two daily AP approval notices (#117 email tables E4) as table-first reports for XB Accounts Notice Email.
// AP Approvals - Daily Notices builds each request with apNoticeRequest. The sender reads a request back into its
// facts (apNoticeFacts), rebuilds it with the same function and accepts it only when the rebuild is identical
// (apNoticeProblem). So the columns, status words and wording are fixed, an invoice number shows its last 3
// characters only, and no amount or free text can pass: the amounts are on the approval page and in the Sheet.
// facts: { kind: 'AP_APPROVE' or 'AP_POSTED', day: 'YYYY-MM-DD' (Singapore), time: 'HH:MM', page: '' or the
//   approval page link, counts: { WAITING } or { POSTED, HELD, NOT_POSTED, CANCELLED, DRY_RUN },
//   entries: up to 20 of { supplier, invoice, dated, state, detail } }
//   supplier  a name matching AP_NOTICE_NAME_RE, or 'Unknown supplier'
//   invoice   '...' and the last 1-3 letters or digits of the invoice number, or 'no number'
//   dated     the invoice date day-first ('5 Nov 2026', apDayFirst), or 'unknown'
//   detail    POSTED: the AutoCount document number or ''; HELD and NOT_POSTED: the poster's reason codes, or '' when
//             the row's note was edited by hand; DRY_RUN: 'post' or 'hold'; otherwise ''
const AP_NOTICE_MAX_ENTRIES = 20;
const AP_NOTICE_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9 &.'-]{0,39}$/;
// A claude.ai page with a path of at most 80 characters, so the Next line (at most 200) always has room for it.
const AP_NOTICE_PAGE_RE = /^https:\/\/claude\.ai\/[A-Za-z0-9\/._-]{1,80}$/;
const AP_NOTICE_CODES_RE = /^[a-z0-9_]{1,64}(?:,[a-z0-9_]{1,64}){0,19}$/;
const AP_NOTICE_MAX_CODES = 120;
const AP_NOTICE_DOC_NO_RE = /^[A-Za-z0-9._\/-]{1,30}$/;
const AP_NOTICE_SEE_NOTE = 'see the note in the Sheet';
// Each state's word in the Status column and its tone. AP_APPROVE shows WAITING as a badge; AP_POSTED shows a
// plain word (green posted, amber held, red not posted, grey cancelled and dry run).
const AP_NOTICE_STATES = {
  WAITING: { word: 'WAITING', tone: 'none' },
  POSTED: { word: 'Posted', tone: 'pos' },
  HELD: { word: 'Held', tone: 'warn' },
  NOT_POSTED: { word: 'Not posted', tone: 'neg' },
  CANCELLED: { word: 'Cancelled', tone: 'muted' },
  DRY_RUN: { word: 'Dry run', tone: 'muted' },
};
const AP_NOTICE_POSTED_STATES = ['POSTED', 'HELD', 'NOT_POSTED', 'CANCELLED', 'DRY_RUN'];
const AP_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const AP_WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
// 'YYYY-MM-DD' (a real calendar date) -> '5 Nov 2026'; anything else -> 'unknown'.
function apDayFirst(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso));
  if (!m) return 'unknown';
  const date = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== m[0]) return 'unknown';
  return Number(m[3]) + ' ' + AP_MONTHS[date.getUTCMonth()] + ' ' + m[1];
}
// One table row: the Status word, its tone, and a grey line under the supplier that says what happens next.
function apNoticeRow(entry) {
  const state = AP_NOTICE_STATES[entry.state];
  const row = { cells: [entry.supplier, entry.invoice, entry.dated, state.word] };
  const reason = entry.detail === '' ? AP_NOTICE_SEE_NOTE : entry.detail;
  let sub = '';
  if (entry.state === 'POSTED' && entry.detail !== '') sub = 'AutoCount ' + entry.detail;
  // A guard hold is checked again on every run; after a refused AutoCount login (ac2_login_refused) the poster
  // makes no login until its night run (#117 decision D1), so that line says tonight. Neither needs staff.
  if (entry.state === 'HELD') sub = (entry.detail.split(',').includes('ac2_login_refused')
    ? 'Tried again tonight by itself, no action needed (' : 'Tried again by itself (') + reason + ')';
  if (entry.state === 'NOT_POSTED') sub = 'Fix the cause, clear Approve and tick it again (' + reason + ')';
  if (entry.state === 'DRY_RUN') sub = 'Would ' + entry.detail;
  if (sub !== '') row.sub = sub;
  if (entry.state !== 'WAITING') row.tones = ['none', 'none', 'none', state.tone];
  return row;
}
// One request for XB Accounts Notice Email: { kind, ref, short, lines, report }. `lines` is the text-only
// fallback the sender uses if the HTML cannot be built: one line per table row, so it still lists every invoice.
function apNoticeRequest(facts) {
  const approve = facts.kind === 'AP_APPROVE';
  const c = facts.counts;
  const total = approve ? c.WAITING : AP_NOTICE_POSTED_STATES.reduce((sum, state) => sum + c[state], 0);
  const short = approve ? c.WAITING + ' waiting' : c.POSTED + ' posted, ' + c.HELD + ' held, ' + c.NOT_POSTED
    + ' not posted, ' + c.CANCELLED + ' cancelled, ' + c.DRY_RUN + ' dry run';
  const rows = facts.entries.map(apNoticeRow);
  const more = total > AP_NOTICE_MAX_ENTRIES ? 'And ' + (total - AP_NOTICE_MAX_ENTRIES) + ' more' : '';
  const where = facts.page !== '' ? 'on the approval page or in the "AP approvals" Sheet: ' + facts.page
    : 'in the "AP approvals" Sheet (Google Drive, Shared with me).';
  const weekday = AP_WEEKDAYS[new Date(facts.day + 'T00:00:00Z').getUTCDay()];
  const report = {
    title: approve ? total + (total === 1 ? ' invoice' : ' invoices') + ' to approve' : 'Invoice posting, last 24 hours',
    status: approve || c.POSTED + c.HELD + c.NOT_POSTED > 0 ? 'TO DO' : 'INFO',
    period: weekday + ' ' + apDayFirst(facts.day) + ', ' + facts.time + ' SGT',
    headline: approve ? 'Nothing posts into AutoCount until someone ticks Approve. Totals and PDFs are in the Sheet.'
      : 'In the last 24 hours: ' + short + '.',
    kpis: [],
    sections: [{
      heading: '',
      kind: 'table',
      columns: [{ label: 'Supplier', align: 'left' }, { label: 'Invoice', align: 'left' }, { label: 'Dated', align: 'left' },
        approve ? { label: 'Status', align: 'left', badge: true } : { label: 'Status', align: 'left' }],
      rows: more === '' ? rows : [...rows, { cells: [more, '', '', ''], style: 'muted' }],
    }],
    notes: [],
    next: approve ? 'Tick Approve ' + where : 'Check posted invoices in AutoCount. Notes are ' + where,
  };
  const lines = [report.title + ' (' + report.status + ', ' + report.period + ')', report.headline,
    'Supplier | Invoice | Dated | Status',
    ...rows.map((row) => '- ' + row.cells.join(' | ') + (row.sub ? ': ' + row.sub : '')),
    ...(more === '' ? [] : [more + '.']),
    'Next: ' + report.next];
  return { kind: facts.kind, ref: (approve ? 'apapprove:' : 'apposted:') + facts.day, short, lines, report };
}
// The facts of a request (the inverse of apNoticeRequest): { facts } or { problem: a fixed NOTICE_* code }. Every
// value is checked against its closed pattern here; apNoticeProblem then rebuilds the request from the facts.
function apNoticeFacts(request) {
  const approve = request.kind === 'AP_APPROVE';
  const ref = new RegExp('^' + (approve ? 'apapprove' : 'apposted') + ':(20\\d{2}-\\d{2}-\\d{2})$').exec(request.ref);
  if (!ref || apDayFirst(ref[1]) === 'unknown') return { problem: 'NOTICE_REF' };
  let counts;
  if (approve) {
    const m = /^(\d{1,4}) waiting$/.exec(request.short);
    if (!m) return { problem: 'NOTICE_SHORT' };
    counts = { WAITING: Number(m[1]) };
  } else {
    const m = /^(\d{1,4}) posted, (\d{1,4}) held, (\d{1,4}) not posted, (\d{1,4}) cancelled, (\d{1,4}) dry run$/
      .exec(request.short);
    if (!m) return { problem: 'NOTICE_SHORT' };
    counts = {};
    AP_NOTICE_POSTED_STATES.forEach((state, i) => { counts[state] = Number(m[i + 1]); });
  }
  const total = Object.keys(counts).reduce((sum, state) => sum + counts[state], 0);
  if (total < 1) return { problem: 'NOTICE_SHORT' };
  const report = request.report;
  const time = /, ([01]\d|2[0-3]):([0-5]\d) SGT$/.exec(report.period);
  if (!time) return { problem: 'NOTICE_REPORT_VALUE' };
  const page = /: (https:\/\/claude\.ai\/[A-Za-z0-9\/._-]{1,80})$/.exec(typeof report.next === 'string' ? report.next : '');
  const entries = [];
  for (const row of report.sections[0].rows.slice(0, AP_NOTICE_MAX_ENTRIES)) {
    const [supplier, invoice, dated, word] = row.cells;
    const state = Object.keys(AP_NOTICE_STATES).find((name) => AP_NOTICE_STATES[name].word === word);
    // The muted "And <n> more" row has no status word: it is not an entry, and the rebuild checks it.
    if (!state && row.style === 'muted') break;
    if (!state || (state === 'WAITING') !== approve) return { problem: 'NOTICE_REPORT_VALUE' };
    const date = /^(\d{1,2}) ([A-Z][a-z]{2}) (20\d{2})$/.exec(dated);
    const iso = date && AP_MONTHS.includes(date[2]) ? date[3] + '-' + String(AP_MONTHS.indexOf(date[2]) + 1).padStart(2, '0')
      + '-' + date[1].padStart(2, '0') : '';
    if (!(supplier === 'Unknown supplier' || AP_NOTICE_NAME_RE.test(supplier))
      || !(invoice === 'no number' || /^\.\.\.[A-Za-z0-9]{1,3}$/.test(invoice))
      || !(dated === 'unknown' || apDayFirst(iso) === dated)) return { problem: 'NOTICE_REPORT_VALUE' };
    const sub = typeof row.sub === 'string' ? row.sub : '';
    const inner = (/\(([^()]*)\)$/.exec(sub) || [])[1];
    let detail = '';
    if (state === 'POSTED' && sub !== '') detail = sub.slice('AutoCount '.length);
    if (state === 'HELD' || state === 'NOT_POSTED') detail = inner === AP_NOTICE_SEE_NOTE ? '' : String(inner);
    if (state === 'DRY_RUN') detail = sub.slice('Would '.length);
    const codesOk = detail === '' || (AP_NOTICE_CODES_RE.test(detail) && detail.length <= AP_NOTICE_MAX_CODES);
    const detailOk = {
      WAITING: detail === '',
      POSTED: detail === '' || AP_NOTICE_DOC_NO_RE.test(detail),
      HELD: codesOk,
      NOT_POSTED: codesOk,
      CANCELLED: detail === '',
      DRY_RUN: detail === 'post' || detail === 'hold',
    };
    if (!detailOk[state]) return { problem: 'NOTICE_REPORT_VALUE' };
    entries.push({ supplier, invoice, dated, state, detail });
  }
  // As many entries as the counts say (at most 20), and no state more often than its count (exactly as often
  // when all are listed).
  if (entries.length !== Math.min(total, AP_NOTICE_MAX_ENTRIES)) return { problem: 'NOTICE_REPORT_VALUE' };
  const listed = (state) => entries.filter((entry) => entry.state === state).length;
  if (Object.keys(counts).some((state) => listed(state) > counts[state]
    || (total <= AP_NOTICE_MAX_ENTRIES && listed(state) !== counts[state]))) return { problem: 'NOTICE_REPORT_VALUE' };
  return { facts: { kind: request.kind, day: ref[1], time: time[1] + ':' + time[2], page: page ? page[1] : '', counts,
    entries } };
}
// '' when the request is exactly what apNoticeRequest builds from its own facts, else a fixed code. Run it after
// the shared report check (xbReportProblem), so the report it reads has a valid shape.
function apNoticeProblem(request) {
  if (request.report === null || typeof request.report !== 'object') return 'NOTICE_KEYS';
  const read = apNoticeFacts(request);
  if (read.problem) return read.problem;
  const want = apNoticeRequest(read.facts);
  const canon = (value) => JSON.stringify(value, (key, v) => (v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, v[k]])) : v));
  if (canon(want.report) !== canon(request.report)) return 'NOTICE_REPORT_VALUE';
  if (canon(want.lines) !== canon(request.lines)) return 'NOTICE_LINES';
  return '';
}
// ==== END xb_ap_approvals.js block "notice" ====
