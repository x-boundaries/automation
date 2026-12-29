// Shared code of the AP approval workflows (#117 G1-AP1): reading the `AP approvals` Sheet by header name,
// SHA-256 and the canonical JSON the AutoCount AP poster checks (autocount-ap-poster/README.md, "The file
// contract"). Source of truth: this file. `python n8n-workflows/scripts/generate_ap_approvals_code.py` copies
// each block into the Code nodes listed in that script; a test fails if a copy differs. Edit here, never the node.
// Offline helpers only: no network, no secret, no business data.

// ==== BEGIN xb_ap_approvals.js block "sheet" (generated: edit n8n-workflows/shared/xb_ap_approvals.js, then run n8n-workflows/scripts/generate_ap_approvals_code.py) ====
// The `AP approvals` Sheet: one row per invoice or bill. Columns are found by their header name in row 1, so a
// moved column still works; a missing or doubled header stops the run (AP_SHEET_COLUMNS). Rows are matched by
// row_id, never by position. approve and undo are the only cells people tick. v2 (#197) adds four columns: the
// three AutoCount codes of a bill (filled from the supplier table; people may change them while the row is
// WAITING) and the reader's check flags. Consignment rows leave them empty.
const AP_HEADERS = ['row_id', 'supplier', 'invoice_no', 'invoice_date', 'due_date', 'total', 'check_result', 'pdf_link',
  'check_note_link', 'approve', 'undo', 'status', 'status_at', 'ac2_doc_no', 'note',
  'creditor_code', 'account_code', 'tax_code', 'check_flags'];
const AP_AUTOMATION_COLUMNS = ['status', 'status_at', 'ac2_doc_no', 'note'];
const AP_CODE_COLUMNS = ['creditor_code', 'account_code', 'tax_code'];
// NO_SUPPLIER: a bill whose supplier has no supplier-table row, or whose mapped creditor is not an active AutoCount
// creditor (the reason starts the note). It can never be approved; Sync moves it to WAITING once both match.
const AP_STATUSES = ['WAITING', 'APPROVED', 'UNDO_REQUESTED', 'DRY_RUN', 'HELD', 'POSTED', 'CANCELLED', 'NO_SUPPLIER'];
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
    for (const name of [...AP_CODE_COLUMNS, 'check_flags']) row[name] = String(get(name)).trim();
    rows.push(row);
  });
  const counts = {};
  rows.forEach((r) => { counts[r.row_id] = (counts[r.row_id] || 0) + 1; });
  const duplicates = Object.keys(counts).filter((id) => counts[id] > 1).sort();
  return { col, rows, invalid, duplicates, letter: (name) => apColumnLetter(col[name]) };
}
// ==== END xb_ap_approvals.js block "sheet" ====

// ==== BEGIN xb_ap_approvals.js block "long-number" (generated: edit n8n-workflows/shared/xb_ap_approvals.js, then run n8n-workflows/scripts/generate_ap_approvals_code.py) ====
// AutoCount keeps at most 30 characters of a supplier invoice number (INVOICE_NO_RE in autocount-ap-poster/xb_ap_poster.py),
// so the poster holds a longer one for good (invoice_no_too_long). Add Row marks such a consignment invoice in check_flags
// and in its note before anyone ticks it; Sync says the same words when the poster has held it.
const AP_NUMBER_MAX = 30;
const AP_FLAG_NUMBER_TOO_LONG = 'number_too_long';
const AP_NUMBER_TOO_LONG = 'the supplier invoice number has more than ' + AP_NUMBER_MAX + ' characters, the most AutoCount takes, so the'
  + ' poster can never post it. Ask accounts to key this bill into AutoCount by hand, then ask the automation owner to drop this row.';
// ==== END xb_ap_approvals.js block "long-number" ====

// ==== BEGIN xb_ap_approvals.js block "supplier" (generated: edit n8n-workflows/shared/xb_ap_approvals.js, then run n8n-workflows/scripts/generate_ap_approvals_code.py) ====
// The supplier table (#197 v2). Two more tabs of the `AP approvals` Sheet, both read by header name:
// - `Suppliers` (people edit it, on the approval page or in the Sheet): which AutoCount creditor, expense account
//   and tax codes the bills of one source (and, optionally, one sender address or registration number) go to.
// - `Lists` (written only by AP Approvals - Refresh Lists, hourly): the AutoCount creditors, accounts and purchase
//   tax codes the drop-downs offer, and the time they were read.
// A bill's supplier comes from its source and this table, never from what the reader read off the PDF. A bill
// with no table row, or whose creditor is not an active AutoCount creditor, is NO_SUPPLIER and never posts. Two
// rows that both match one bill (or a damaged row among them) stop: nothing is guessed.
const AP_SUPPLIER_HEADERS = ['source', 'match_value', 'supplier_label', 'handling', 'creditor_code', 'account_code',
  'tax_code', 'nontax_code', 'note'];
const AP_LISTS_HEADERS = ['creditor_code', 'creditor_name', 'creditor_active', 'account_code', 'account_name',
  'account_type', 'account_active', 'tax_code', 'tax_rate', 'tax_description', 'as_at'];
// The intakes that write bill rows (kind expense_ap). ap_inbox is the AP inbox Drive folder where accounts drop an
// unlocked PDF or a scan of a bill that never comes by email (owner, INT-AUT197-004): its table rows must name the
// registration number printed on the bill (match_value), because that folder holds many suppliers' bills.
const AP_BILL_SOURCES = ['energygrid', 'simba', 'courier', 'town_council', 'ap_inbox'];
const AP_MATCH_REQUIRED = ['ap_inbox'];
// consignment rows document the existing Brimag/Hermes PI path (handling consignment); bills use handling post.
const AP_SUPPLIER_SOURCES = [...AP_BILL_SOURCES, 'consignment'];
const AP_HANDLINGS = ['post', 'consignment'];
// An AutoCount code: printable ASCII, no leading or trailing space, at most 24 characters.
const AP_CODE_RE = /^[\x21-\x7E](?:[\x20-\x7E]{0,22}[\x21-\x7E])?$/;
const AP_LABEL_RE = /^[\x21-\x7E](?:[\x20-\x7E]{0,58}[\x21-\x7E])?$/;
const AP_MATCH_RE = /^[\x21-\x7E](?:[\x20-\x7E]{0,98}[\x21-\x7E])?$/;
// The reader's check flags (plan section 3.3), shown in red on the page. Add Row works out sums_off and gst_off
// itself as well, so a reader can never hide them.
const AP_BILL_FLAGS = ['sums_off', 'gst_off', 'not_in_pdf', 'scanned', 'supplier_mismatch', 'date_odd', 'total_jump'];
const apCell = (value) => (value === undefined || value === null ? '' : value === true ? 'TRUE' : value === false ? 'FALSE'
  : String(value).trim());
// A match value or a bill's sender or registration number, compared without case or spaces.
const apMatchKey = (value) => String(value === undefined || value === null ? '' : value).toLowerCase().replace(/\s+/g, '');
// Rows of one tab read by header name: { col, rows: [{ row_number, <header>: trimmed text }] }. A missing or doubled
// header throws `<code>: <name>`; rows with every cell empty are left out.
function apReadTable(values, headers, code) {
  if (!Array.isArray(values) || values.length === 0 || !Array.isArray(values[0])) throw new Error(code + ': no header row');
  const header = values[0].map((h) => apCell(h));
  const col = {};
  for (const name of headers) {
    const at = header.indexOf(name);
    if (at < 0 || header.indexOf(name, at + 1) >= 0) throw new Error(code + ': ' + name);
    col[name] = at;
  }
  if (values.length - 1 > AP_MAX_ROWS) throw new Error(code + ': too many rows');
  const rows = [];
  values.slice(1).forEach((cells, index) => {
    const row = { row_number: index + 2 };
    for (const name of headers) row[name] = apCell(Array.isArray(cells) ? cells[col[name]] : '');
    if (headers.some((name) => row[name] !== '')) rows.push(row);
  });
  return { col, rows };
}
// The Suppliers tab. Each row gets `problem`: '' when it is usable, else what is wrong with it (a damaged row that
// a bill would match stops that bill: AP_SUPPLIERS_INVALID).
function apReadSuppliers(values) {
  const table = apReadTable(values, AP_SUPPLIER_HEADERS, 'AP_SUPPLIERS_COLUMNS');
  for (const row of table.rows) {
    const post = row.handling === 'post';
    row.problem = !AP_SUPPLIER_SOURCES.includes(row.source) ? 'source'
      : !AP_HANDLINGS.includes(row.handling) || (row.source === 'consignment') !== (row.handling === 'consignment') ? 'handling'
        : !(row.match_value === '' || AP_MATCH_RE.test(row.match_value)) ? 'match_value'
          : AP_MATCH_REQUIRED.includes(row.source) && row.match_value === '' ? 'match_value'
            : !AP_LABEL_RE.test(row.supplier_label) ? 'supplier_label'
              : !AP_CODE_RE.test(row.creditor_code) ? 'creditor_code'
                : !(post ? AP_CODE_RE.test(row.account_code) : row.account_code === '' || AP_CODE_RE.test(row.account_code)) ? 'account_code'
                  : !(post ? AP_CODE_RE.test(row.tax_code) : row.tax_code === '' || AP_CODE_RE.test(row.tax_code)) ? 'tax_code'
                    : !(row.nontax_code === '' || AP_CODE_RE.test(row.nontax_code)) ? 'nontax_code' : '';
  }
  return table;
}
// The Lists tab: { creditors, accounts, taxes: { <code>: {...} }, as_at }. A code listed twice keeps its first row.
function apReadLists(values) {
  const table = apReadTable(values, AP_LISTS_HEADERS, 'AP_LISTS_COLUMNS');
  // No prototype: a code such as `constructor` is never "found" by `in`.
  const lists = { creditors: Object.create(null), accounts: Object.create(null), taxes: Object.create(null), as_at: '' };
  const active = (text) => text.toUpperCase() === 'TRUE';
  for (const row of table.rows) {
    if (AP_CODE_RE.test(row.creditor_code) && !(row.creditor_code in lists.creditors)) {
      lists.creditors[row.creditor_code] = { name: row.creditor_name, active: active(row.creditor_active) };
    }
    if (AP_CODE_RE.test(row.account_code) && !(row.account_code in lists.accounts)) {
      lists.accounts[row.account_code] = { name: row.account_name, type: row.account_type, active: active(row.account_active) };
    }
    if (AP_CODE_RE.test(row.tax_code) && !(row.tax_code in lists.taxes)) {
      lists.taxes[row.tax_code] = { rate: row.tax_rate, description: row.tax_description };
    }
    if (lists.as_at === '' && row.as_at !== '') lists.as_at = row.as_at;
  }
  return lists;
}
// The supplier-table rows a bill matches: same source, and an empty match_value or one equal (without case or
// spaces) to the bill's sender address or registration number. bill: { source, sender, reg_no }.
// { outcome: 'none' | 'one' | 'many' | 'invalid', row }.
function apFindSupplier(suppliers, bill) {
  const sender = apMatchKey(bill.sender);
  const regNo = apMatchKey(bill.reg_no);
  const hits = suppliers.rows.filter((row) => {
    if (row.source !== bill.source) return false;
    const key = apMatchKey(row.match_value);
    return key === '' || (sender !== '' && key === sender) || (regNo !== '' && key === regNo);
  });
  if (hits.some((row) => row.problem !== '' || row.handling !== 'post')) return { outcome: 'invalid', row: null };
  if (hits.length > 1) return { outcome: 'many', row: null };
  return hits.length === 1 ? { outcome: 'one', row: hits[0] } : { outcome: 'none', row: null };
}
// Where a bill goes: { status: 'WAITING', row, codes } with the table's defaults, { status: 'NO_SUPPLIER', reason,
// row } (no_mapping, or creditor_missing: the creditor is not in the Lists tab or not active), or { error } with a
// fixed code (AP_SUPPLIER_AMBIGUOUS, AP_SUPPLIERS_INVALID) when the table itself must be fixed first.
function apResolveBill(suppliers, lists, bill) {
  const found = apFindSupplier(suppliers, bill);
  if (found.outcome === 'many') return { error: 'AP_SUPPLIER_AMBIGUOUS' };
  if (found.outcome === 'invalid') return { error: 'AP_SUPPLIERS_INVALID' };
  if (found.outcome === 'none') return { status: 'NO_SUPPLIER', reason: 'no_mapping', row: null };
  const creditor = lists.creditors[found.row.creditor_code];
  if (!creditor || !creditor.active) return { status: 'NO_SUPPLIER', reason: 'creditor_missing', row: found.row };
  return { status: 'WAITING', row: found.row, codes: { creditor_code: found.row.creditor_code,
    account_code: found.row.account_code, tax_code: found.row.tax_code } };
}
const AP_NOTE_NO_SUPPLIER = 'No matching supplier (';
// The note of a NO_SUPPLIER row: the reason first (Sync and Daily Notices read it back), then what to do.
function apNoSupplierNote(reason, bill, row, ticked) {
  const seen = [bill.reg_no ? 'registration number on the bill ' + bill.reg_no : '', bill.sender ? 'sent by ' + bill.sender : '']
    .filter(Boolean).join(', ');
  const text = reason === 'creditor_missing'
    ? AP_NOTE_NO_SUPPLIER + 'creditor_missing): the supplier table sends this bill to creditor ' + (row ? row.creditor_code : '?')
      + ', which is not an active AutoCount creditor. Ask accounts to create it in AutoCount; it appears in the list within'
      + ' about an hour.'
    : AP_NOTE_NO_SUPPLIER + 'no_mapping): no supplier-table row for source ' + bill.source + (seen ? ' (' + seen + ')' : '')
      + '. Add one on the approval page (Add to supplier table) or in the Suppliers tab.';
  return text + (ticked ? ' Approve does nothing until then: clear it.' : '');
}
// 'no_mapping' or 'creditor_missing' from a NO_SUPPLIER row's note, or '' when it starts with neither.
function apNoSupplierReason(note) {
  const m = /^No matching supplier \((no_mapping|creditor_missing)\)/.exec(String(note));
  return m ? m[1] : '';
}
// The codes Sync writes into an approved bill at the tick: the row's three codes as they are at that moment, and
// the supplier table's nontax_code when the bill has lines without GST. { codes }, or { problem: plain words, where }
// with where 'table' (fixed in the supplier table, on the page or in the Sheet) or 'row' (a code of this row: the
// page refuses to change a ticked row, so it is fixed in the Sheet or by accounts in AutoCount).
function apTickCodes(row, suppliers, lists, payload) {
  const found = apFindSupplier(suppliers, payload);
  if (found.outcome !== 'one') return { problem: 'the supplier table no longer has exactly one usable row for this bill', where: 'table' };
  const creditor = lists.creditors[row.creditor_code];
  if (!creditor || !creditor.active) return { problem: 'creditor_code ' + (row.creditor_code || '(empty)') + ' is not an active AutoCount creditor', where: 'row' };
  const account = lists.accounts[row.account_code];
  if (!account || !account.active) return { problem: 'account_code ' + (row.account_code || '(empty)') + ' is not an active AutoCount account', where: 'row' };
  const taxed = payload.lines.some((line) => line.taxable === true);
  const untaxed = payload.lines.some((line) => line.taxable === false);
  if (taxed && !(row.tax_code in lists.taxes)) return { problem: 'tax_code ' + (row.tax_code || '(empty)') + ' is not an AutoCount purchase tax code', where: 'row' };
  const nontax = untaxed ? found.row.nontax_code : '';
  if (untaxed && !(nontax in lists.taxes)) {
    return { problem: 'this bill has lines without GST and the supplier table has no usable nontax_code for it', where: 'table' };
  }
  return { codes: { creditor_code: row.creditor_code, account_code: row.account_code, tax_code: taxed ? row.tax_code : '',
    nontax_code: nontax } };
}
// The values.batchGet answer of the Approvals, Suppliers and Lists tabs (in that order): three `values` arrays.
function apBatchValues(answer, code) {
  const ranges = answer && answer.statusCode === 200 && answer.body && Array.isArray(answer.body.valueRanges)
    ? answer.body.valueRanges : null;
  if (!ranges || ranges.length !== 3) throw new Error(code + ': HTTP ' + (answer && answer.statusCode));
  return ranges.map((range) => (range && Array.isArray(range.values) ? range.values : []));
}
// ==== END xb_ap_approvals.js block "supplier" ====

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
//   approval page link, counts: { WAITING } with BY_HAND and NO_SUPPLIER only when they are at least 1 (with neither, the
//   notice is exactly the v1 one) or { POSTED, HELD, NOT_POSTED, CANCELLED, DRY_RUN },
//   entries: [{ supplier, invoice, dated, state, detail }] (AP_APPROVE: NO_SUPPLIER rows first), cut to what a table shows }
//   supplier  a name matching AP_NOTICE_NAME_RE, or 'Unknown supplier'
//   invoice   '...' and the last 1-3 letters or digits of the invoice number, or 'no number'
//   dated     the invoice date day-first ('5 Nov 2026', apDayFirst), or 'unknown'
//   detail    POSTED: the AutoCount document number or ''; HELD and NOT_POSTED: the poster's reason codes, or '' when
//             the row's note was edited by hand; DRY_RUN: 'post' or 'hold'; NO_SUPPLIER: 'no_mapping',
//             'creditor_missing' or '' (note edited by hand); otherwise ''
// A NO_SUPPLIER row shows the CHECK badge (the badge words are one closed set for every notice) with a grey line
// that starts "No matching supplier". BY_HAND is a waiting row that Add Row marked "Do not approve": it stands in a
// table of its own, so nobody reads it as one to approve.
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
  NO_SUPPLIER: { word: 'CHECK', tone: 'none' },
  BY_HAND: { word: 'By hand', tone: 'warn' },
  POSTED: { word: 'Posted', tone: 'pos' },
  HELD: { word: 'Held', tone: 'warn' },
  NOT_POSTED: { word: 'Not posted', tone: 'neg' },
  CANCELLED: { word: 'Cancelled', tone: 'muted' },
  DRY_RUN: { word: 'Dry run', tone: 'muted' },
};
const AP_NOTICE_POSTED_STATES = ['POSTED', 'HELD', 'NOT_POSTED', 'CANCELLED', 'DRY_RUN'];
// The tables of each notice, in order: which states a table holds and how many rows it lists. An empty table is left out.
// The two of AP_APPROVE together stay within the 40 lines of the text-only fallback.
const AP_NOTICE_TABLES = {
  AP_APPROVE: [{ heading: '', states: ['WAITING', 'NO_SUPPLIER'], badge: true, max: 20 },
    { heading: 'Do not approve', states: ['BY_HAND'], badge: false, max: 10,
      intro: 'Do not tick these: the invoice number is too long for AutoCount. Ask accounts to key them into AutoCount by hand,'
        + ' then ask the automation owner to drop the rows.' }],
  AP_POSTED: [{ heading: '', states: AP_NOTICE_POSTED_STATES, badge: false, max: 20 }],
};
// What a held row says when trying again changes nothing, or only tonight. The first code that the row has counts, in the
// order of Sync's notes (fromResult in Decide Changes). Any other hold is checked again on every run.
const AP_NOTICE_HELD_SUBS = [
  ['invoice_no_too_long', 'Accounts key it into AutoCount by hand'],
  ['supplier_invoice_no_used_by_cancelled', 'Accounts key it by hand, with a suffix on the number such as -R1'],
  // After a refused AutoCount login the poster makes no login until its night run (#117 decision D1).
  ['ac2_login_refused', 'Tried again tonight by itself, no action needed'],
];
const apNoticeHeldSub = (codes) => AP_NOTICE_HELD_SUBS.find(([code]) => codes.split(',').includes(code));
// The poster's codes as the notice shows them: a list that is too long is cut to the code that decides what to do, or to none.
function apNoticeCodes(codes) {
  return codes.length <= AP_NOTICE_MAX_CODES ? codes : (apNoticeHeldSub(codes) || [''])[0];
}
const AP_NOTICE_NO_SUPPLIER_SUB = {
  no_mapping: 'No matching supplier: add a supplier-table row on the approval page',
  creditor_missing: 'No matching supplier: the creditor is not in AutoCount yet (ask accounts)',
  '': 'No matching supplier: see the note in the Sheet',
};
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
  if (entry.state === 'HELD') sub = (apNoticeHeldSub(entry.detail) || ['', 'Tried again by itself'])[1] + ' (' + reason + ')';
  if (entry.state === 'NOT_POSTED') sub = 'Fix the cause, clear Approve and tick it again (' + reason + ')';
  if (entry.state === 'DRY_RUN') sub = 'Would ' + entry.detail;
  if (entry.state === 'NO_SUPPLIER') sub = AP_NOTICE_NO_SUPPLIER_SUB[entry.detail];
  if (sub !== '') row.sub = sub;
  if (state.tone !== 'none') row.tones = ['none', 'none', 'none', state.tone];
  return row;
}
// One request for XB Accounts Notice Email: { kind, ref, short, lines, report }. `lines` is the text-only
// fallback the sender uses if the HTML cannot be built: one line per table row, so it still lists every invoice.
function apNoticeRequest(facts) {
  const approve = facts.kind === 'AP_APPROVE';
  const c = facts.counts;
  const none = approve && c.NO_SUPPLIER > 0 ? c.NO_SUPPLIER : 0;
  const byHand = approve && c.BY_HAND > 0 ? c.BY_HAND : 0;
  const onlyByHand = byHand > 0 && c.WAITING + none === 0;
  const short = approve ? c.WAITING + ' waiting' + (byHand ? ', ' + byHand + ' to key by hand' : '')
    + (none ? ', ' + none + ' no supplier' : '') : c.POSTED + ' posted, '
    + c.HELD + ' held, ' + c.NOT_POSTED + ' not posted, ' + c.CANCELLED + ' cancelled, ' + c.DRY_RUN + ' dry run';
  const invoices = (n) => n + (n === 1 ? ' invoice' : ' invoices');
  const tables = [];
  for (const { heading, intro, states, badge, max } of AP_NOTICE_TABLES[facts.kind]) {
    const total = states.reduce((sum, state) => sum + (c[state] || 0), 0);
    if (total === 0) continue;
    const rows = facts.entries.filter((entry) => states.includes(entry.state)).slice(0, max).map(apNoticeRow);
    tables.push({ rows, more: total > max ? 'And ' + (total - max) + ' more' : '', heading, intro, badge });
  }
  const where = facts.page !== '' ? 'on the approval page or in the "AP approvals" Sheet: ' + facts.page
    : 'in the "AP approvals" Sheet (Google Drive, Shared with me).';
  const weekday = AP_WEEKDAYS[new Date(facts.day + 'T00:00:00Z').getUTCDay()];
  const report = {
    title: !approve ? 'Invoice posting, last 24 hours' : onlyByHand ? invoices(byHand) + ' to key by hand'
      : !none && !byHand ? invoices(c.WAITING) + ' to approve' : c.WAITING + ' to approve'
        + (byHand ? ', ' + byHand + ' to key by hand' : '') + (none ? ', ' + none + ' with no matching supplier' : ''),
    status: approve || c.POSTED + c.HELD + c.NOT_POSTED > 0 ? 'TO DO' : 'INFO',
    period: weekday + ' ' + apDayFirst(facts.day) + ', ' + facts.time + ' SGT',
    headline: !approve ? 'In the last 24 hours: ' + short + '.'
      : onlyByHand ? 'The automation cannot post these into AutoCount. Totals and PDFs are in the Sheet.'
        : 'Nothing posts into AutoCount until someone ticks Approve. Totals and PDFs are in the Sheet.' + (none
          ? ' A bill with no matching supplier needs a supplier-table row and its creditor in AutoCount first.' : ''),
    kpis: [],
    sections: tables.map(({ rows, more, heading, intro, badge }) => ({
      heading,
      ...(intro ? { intro } : {}),
      kind: 'table',
      columns: [{ label: 'Supplier', align: 'left' }, { label: 'Invoice', align: 'left' }, { label: 'Dated', align: 'left' },
        badge ? { label: 'Status', align: 'left', badge } : { label: 'Status', align: 'left' }],
      rows: more === '' ? rows : [...rows, { cells: [more, '', '', ''], style: 'muted' }],
    })),
    notes: [],
    next: !approve ? 'Check posted invoices in AutoCount. Notes are ' + where
      : onlyByHand ? 'Key them into AutoCount by hand. They are ' + where
        : byHand ? 'Tick Approve on the WAITING rows only, ' + where : 'Tick Approve ' + where,
  };
  const lines = [report.title + ' (' + report.status + ', ' + report.period + ')', report.headline,
    'Supplier | Invoice | Dated | Status',
    ...tables.flatMap(({ rows, more, heading, intro }) => [...(heading ? [heading] : []), ...(intro ? [intro] : []),
      ...rows.map((row) => '- ' + row.cells.join(' | ') + (row.sub ? ': ' + row.sub : '')), ...(more === '' ? [] : [more + '.'])]),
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
    const m = /^(\d{1,4}) waiting(?:, ([1-9]\d{0,3}) to key by hand)?(?:, ([1-9]\d{0,3}) no supplier)?$/.exec(request.short);
    if (!m) return { problem: 'NOTICE_SHORT' };
    counts = { WAITING: Number(m[1]), ...(m[2] ? { BY_HAND: Number(m[2]) } : {}), ...(m[3] ? { NO_SUPPLIER: Number(m[3]) } : {}) };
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
  const tables = AP_NOTICE_TABLES[request.kind];
  const states = tables.flatMap((table) => table.states);
  // Every row but the muted "And <n> more" ones, which have no status word: the rebuild checks those, and which table a row is in.
  const listedRows = report.sections.flatMap((section) => section.rows).filter((row) => !(row.style === 'muted' && row.cells[3] === ''));
  for (const row of listedRows) {
    const [supplier, invoice, dated, word] = row.cells;
    // CHECK is NO_SUPPLIER: the only state with that word.
    const state = Object.keys(AP_NOTICE_STATES).find((name) => AP_NOTICE_STATES[name].word === word);
    if (!state || !states.includes(state)) return { problem: 'NOTICE_REPORT_VALUE' };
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
    if (state === 'NO_SUPPLIER') {
      const known = Object.keys(AP_NOTICE_NO_SUPPLIER_SUB).find((key) => AP_NOTICE_NO_SUPPLIER_SUB[key] === sub);
      detail = known === undefined ? null : known;
    }
    const codesOk = detail === '' || (AP_NOTICE_CODES_RE.test(detail) && detail.length <= AP_NOTICE_MAX_CODES);
    const detailOk = {
      WAITING: detail === '',
      NO_SUPPLIER: detail !== null,
      BY_HAND: detail === '',
      POSTED: detail === '' || AP_NOTICE_DOC_NO_RE.test(detail),
      HELD: codesOk,
      NOT_POSTED: codesOk,
      CANCELLED: detail === '',
      DRY_RUN: detail === 'post' || detail === 'hold',
    };
    if (!detailOk[state]) return { problem: 'NOTICE_REPORT_VALUE' };
    entries.push({ supplier, invoice, dated, state, detail });
  }
  // Per table: as many entries as the counts say (at most its max), and no state more often than its count (so exactly as
  // often when all are listed).
  const listed = (state) => entries.filter((entry) => entry.state === state).length;
  const sum = (of, count) => of.reduce((n, state) => n + count(state), 0);
  const counted = (state) => counts[state] || 0;
  if (tables.some((table) => sum(table.states, listed) !== Math.min(sum(table.states, counted), table.max)
    || table.states.some((state) => listed(state) > counted(state)))) return { problem: 'NOTICE_REPORT_VALUE' };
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
