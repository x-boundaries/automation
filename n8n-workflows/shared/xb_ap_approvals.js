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
