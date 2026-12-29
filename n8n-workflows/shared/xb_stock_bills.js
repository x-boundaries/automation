// Shared code of the stock bill check (#197 row 24). Edit here, then run
//   python n8n-workflows/scripts/generate_stock_bills_code.py
// which copies each named block into the n8n Code nodes that use it (--check in CI).
//
// Blocks, in the order a node must carry them (after "decimal" of xb_bill_reader.js and "hash" of xb_ap_approvals.js):
//   bills    the two tabs, the supplier table, one bill out of its copies (needs decimal; the row ids need hash too)
//   find     which files to read and which row each invoice belongs to (needs decimal, hash, bills)
//   compare  one bill against AutoCount's orders and goods received (needs decimal, hash, bills)
//   plan     what the AutoCount poster may post of a compared bill, or why staff key it (needs decimal, bills, compare)
//   queue    the hand-over: which file goes to the poster, and its answer in plain words (needs hash, bills)
// Nothing here writes anywhere. Amounts and quantities are exact text; an empty text means unknown, never 0.

// ==== BEGIN xb_stock_bills.js block "bills" (generated: edit n8n-workflows/shared/xb_stock_bills.js, then run n8n-workflows/scripts/generate_stock_bills_code.py) ====
const SB_COLUMNS = ['row_id', 'supplier', 'invoice_no', 'document', 'invoice_date', 'due_date', 'currency', 'goods', 'freight',
  'other_charges', 'discount', 'tax', 'total', 'file_link', 'other_copies', 'orders', 'receipts', 'result', 'differences', 'difference_count',
  'checked_at', 'check_id', 'approve', 'approved_check', 'status', 'ac2_invoice', 'use_receipts', 'set_aside', 'note', 'read_files',
  'undo', 'posting', 'posting_note', 'sent_at'];
// People (and the approval page) fill these. The workflows only read them.
const SB_PEOPLE = ['approve', 'approved_check', 'use_receipts', 'set_aside', 'undo'];
const SB_HEAD = ['supplier', 'invoice_no', 'invoice_date', 'due_date', 'currency', 'goods', 'freight', 'other_charges', 'discount',
  'tax', 'total'];
const SB_SUPPLIER_COLUMNS = ['supplier', 'creditor_code', 'currency', 'file_name_contains', 'folder_id', 'printed_name',
  'tax_expected', 'active'];
const SB_READING_SCHEMA = 'xb.stock_bill_reading.v1';
const SB_NO_CENTS = ['JPY', 'KRW', 'VND'];
// The states of `posting` in which a file of the row may still wait for the AutoCount poster, or an answer for the row.
const SB_POSTING_OPEN = ['SENT', 'HELD', 'DRY RUN', 'NOT SENT', 'NOT TAKEN BACK', 'WITHDRAWN', 'UNDO ASKED'];
const SB_ID_RE = /^[A-Za-z0-9_-]{10,100}$/;

const sbText = (value) => String(value === null || value === undefined ? '' : value).replace(/\s+/g, ' ').trim();
const sbName = (value) => sbText(value).normalize('NFKC').toUpperCase().replace(/[^\p{L}\p{N}]/gu, '');
// An invoice, order or receipt number as people type it: INV#70001, Inv-70001 and 70001 are the same one.
const sbKey = (value) => sbName(value).replace(/^(?:INVOICE|INV)(?:NO|NUMBER)?(?=\d)/, '');
// A number as text, up to 10 decimals (AutoCount keeps 8 in a price). Anything else is null: unknown.
function sbNum(value) {
  const m = /^(-?)(\d{1,15})(?:\.(\d{1,10}))?$/.exec(sbText(value));
  return m ? xbDec.make(BigInt(m[1] + m[2] + (m[3] || '')), (m[3] || '').length) : null;
}
// The sum, or null when one of them is unknown.
const sbSum = (list) => list.reduce((sum, d) => (sum && d ? xbDec.add(sum, d) : null), xbDec.zero);
const sbPlaces = (currency) => (SB_NO_CENTS.includes(currency) ? 0 : 2);
const sbMoney = (d, currency) => (d ? xbDec.text(d, sbPlaces(currency)) : '');
const sbLink = (fileId) => 'https://drive.google.com/file/d/' + fileId + '/view';
const sbLinkId = (link) => (/\/file\/d\/([A-Za-z0-9_-]{10,100})\//.exec(String(link || '')) || [])[1] || '';

// Rows of one tab by column name. `values` is a Sheets answer (row 1 = headings, UNFORMATTED_VALUE: a ticked box is true).
function sbReadTab(values, columns) {
  if (!Array.isArray(values) || !Array.isArray(values[0])) throw new Error('SB_SHEET_COLUMNS: no heading row');
  const heading = values[0].map(sbText);
  const col = {};
  for (const name of columns) {
    col[name] = heading.indexOf(name);
    if (col[name] < 0 || heading.lastIndexOf(name) !== col[name]) throw new Error('SB_SHEET_COLUMNS: ' + name);
  }
  const rows = values.slice(1).map((cells, i) => ({
    row: i + 2, cells: Object.fromEntries(columns.map((name) => [name, cells[col[name]] === undefined || cells[col[name]] === null ? '' : cells[col[name]]])),
  }));
  return { rows, col };
}
function sbColumnLetter(index) {
  let letters = '';
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) letters = String.fromCharCode(65 + ((n - 1) % 26)) + letters;
  return letters;
}
// The rows that hold a bill, by row_id. A row_id that stands twice belongs to no row: nothing is written to either.
function sbRowsById(rows) {
  const byId = new Map();
  const twice = [];
  for (const row of rows) {
    const id = sbText(row.cells.row_id);
    if (!id) continue;
    if (byId.has(id)) twice.push(id); else byId.set(id, row);
  }
  for (const id of twice) byId.delete(id);
  return { byId, twice: [...new Set(twice)] };
}
// One Sheets batchUpdate body for [{ row, cells }], cell by cell. Never a column that people fill.
function sbSheetUpdate(tab, col, writes) {
  const data = [];
  for (const { row, cells } of writes) {
    for (const [name, value] of Object.entries(cells)) {
      if (SB_PEOPLE.includes(name) || !(name in col)) throw new Error('SB_WRITE_COLUMN: ' + name);
      data.push({ range: "'" + tab.replace(/'/g, "''") + "'!" + sbColumnLetter(col[name]) + row, values: [[value]] });
    }
  }
  return { valueInputOption: 'RAW', data };
}
// After a write: which rows do not hold what was written (moved by a sort, or changed by hand)?
function sbNotWritten(rows, wanted) {
  const { byId } = sbRowsById(rows);
  return wanted.filter(({ row_id: id, cells }) => {
    const row = byId.get(id);
    return !row || Object.entries(cells).some(([name, value]) => String(row.cells[name]) !== String(value));
  }).map(({ row_id: id }) => id);
}

// The supplier table. `problem` says in plain words why a row cannot be used; a row that is not active is left out.
function sbSuppliers(rows) {
  const yes = (value) => value === true || /^(yes|true)$/i.test(sbText(value));
  const parts = (value) => sbText(value).split('|').map(sbText).filter(Boolean);
  const list = rows.filter(({ cells }) => yes(cells.active)).map(({ row, cells }) => {
    const folder = sbText(cells.folder_id);
    const tax = sbText(cells.tax_expected).toLowerCase();
    const s = {
      row, supplier: sbText(cells.supplier), creditor_code: sbText(cells.creditor_code), currency: sbText(cells.currency).toUpperCase(),
      patterns: parts(cells.file_name_contains).map((p) => p.toLowerCase()),
      // The folder's web address may be pasted instead of its id.
      folder_id: (/\/folders\/([A-Za-z0-9_-]+)/.exec(folder) || [])[1] || folder,
      printed: parts(cells.printed_name).map(sbName).filter(Boolean),
      tax_expected: ['yes', 'true'].includes(tax), problem: '',
    };
    if (!s.supplier) s.problem = 'supplier is empty';
    else if (!s.creditor_code) s.problem = 'creditor_code is empty';
    else if (!/^[A-Z]{3}$/.test(s.currency)) s.problem = 'currency is not a code like USD';
    else if (s.folder_id && !SB_ID_RE.test(s.folder_id)) s.problem = 'folder_id is not a Google Drive folder';
    else if (!['yes', 'no', 'true', 'false'].includes(tax)) s.problem = 'tax_expected must be yes or no';
    return s;
  });
  // One supplier may have two rows (two folders). They must then say the same, and two names never share one code.
  for (const s of list) {
    const clash = list.find((o) => o !== s && (o.supplier === s.supplier
      ? o.creditor_code !== s.creditor_code || o.currency !== s.currency || o.tax_expected !== s.tax_expected
      : o.creditor_code !== '' && o.creditor_code === s.creditor_code));
    if (!s.problem && clash) s.problem = 'it does not fit row ' + clash.row + ' (same supplier or same creditor_code)';
  }
  return list;
}
// Which supplier sent this file? By the printed name and by the folder it lies in; both must fit where both are known.
// Returns { supplier } or { supplier: null, reason }.
function sbFindSupplier(file, printedName, suppliers) {
  const fileName = sbText(file.file_name).toLowerCase();
  const printed = sbName(printedName);
  const named = (s) => s.patterns.some((p) => fileName.includes(p));
  const once = (list) => [...new Map(list.map((s) => [s.supplier + '|' + s.problem, s])).values()];
  const byPlace = once(suppliers.filter((s) => s.folder_id && file.folders.includes(s.folder_id) && (!s.patterns.length || named(s))));
  const byPrint = printed ? once(suppliers.filter((s) => s.printed.some((p) => printed.includes(p)))) : [];
  const says = printedName ? ' The bill prints "' + sbText(printedName).slice(0, 80) + '".' : '';
  let found = [];
  if (byPrint.length) {
    found = byPlace.length ? byPrint.filter((s) => byPlace.some((o) => o.supplier === s.supplier)) : byPrint;
    if (!found.length) return { supplier: null, reason: 'The bill lies in the folder of ' + byPlace[0].supplier + ' but prints the name of ' + byPrint[0].supplier + '.' };
  } else if (byPlace.length) {
    found = byPlace;
    if (printed && found.every((s) => s.printed.length)) {
      return { supplier: null, reason: 'The folder is the one of ' + found[0].supplier + ', but its printed_name in Stock suppliers does not fit.' + says };
    }
  } else if (!printed) {
    found = once(suppliers.filter(named));
  }
  if (!found.length) return { supplier: null, reason: 'No active row in Stock suppliers fits this bill.' + says };
  const bad = found.find((s) => s.problem);
  if (bad) return { supplier: null, reason: 'Row ' + bad.row + ' of Stock suppliers cannot be used: ' + bad.problem + '.' };
  if (found.length > 1) return { supplier: null, reason: 'More than one row in Stock suppliers fits this bill: ' + found.map((s) => s.supplier || 'row ' + s.row).join(', ') + '.' };
  return { supplier: found[0], reason: '' };
}

// The invoice number stands in the file name (INV/2026/0012 may be INV-2026-0012 there).
function sbNameHas(fileName, number) {
  const parts = sbText(number).split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  return parts.join('').length >= 4 && new RegExp('(?<![\\p{L}\\p{N}])(?:inv(?:oice)?(?:no)?)?' + parts.join('[^\\p{L}\\p{N}]*') + '(?![\\p{L}\\p{N}])', 'iu').test(sbText(fileName));
}

const SB_CANNOT_READ = {
  headings_unknown: 'the column headings of the Excel file are not known', invoice_number_missing: 'no invoice number could be read',
  no_lines: 'the file has no lines', several_currencies: 'the file has two currencies in one invoice', several_invoices: 'the PDF holds more than one invoice: split it',
  file_locked_or_damaged: 'the file is locked or damaged: save a copy without the password', not_excel_or_pdf: 'the file is no PDF or Excel file',
  file_too_big: 'the file is too big', too_many_pages: 'the PDF has too many pages', too_long: 'the bill is too long to keep',
  sheet_not_found: 'the Excel file does not have the sheet it should', cut_off: 'the bill is too long for the AI service',
  ai_refused: 'the AI service would not read it', ai_unusable: 'the AI service gave no usable answer',
};
const SB_READER_WORDS = {
  line_sum_off: 'does not add up', total_off: 'printed, but could not be read', pieces_off: 'the printed piece count differs from the lines',
  not_in_pdf: 'was read, but does not stand in the text of the PDF', file_name_differs: 'the file name holds another number than the bill',
  scan: 'a scan: check every line by eye', not_read: 'printed, but could not be read', currency_unsure: 'the currency is not certain',
  barcode_not_read: 'the barcode could not be read', order_ref_unclear: 'two order numbers on one line', more_sheets: 'only the first sheet of the Excel file was read',
};
// These say all without the name of the field.
const SB_READER_NO_FIELD = ['pieces_off', 'file_name_differs', 'scan', 'currency_unsure', 'more_sheets'];
// How well the reader could read a value. In a copy whose value is not used, that says nothing about the bill. Every other
// kind says that the paper itself does not add up, so it is told for each copy.
const SB_READER_ABOUT_READING = ['scan', 'not_read', 'not_in_pdf', 'currency_unsure', 'barcode_not_read', 'order_ref_unclear'];
// What the reader was not sure about, one sentence per kind. A warning that nobody knows here is told by its own name.
function sbReaderNotes(form) {
  const kinds = new Map();
  for (const { code, field, line } of form.problem_details || []) {
    let words = SB_READER_WORDS[code] || sbText(code).replace(/_/g, ' ');
    let where = line ? 'line ' + line : sbText(field).replace(/_/g, ' ');
    if (code === 'total_off' && field === 'total') {
      // sbBill adds up a bill with a total again, with all copies at hand. The total of a whole Excel file it never sees.
      if (form.read_from !== 'spreadsheet' || form.total) continue;
      words = 'the total in the Excel file could not be read, or does not fit its lines and charges';
      where = '';
    } else if (code === 'total_off' && field === 'charges') {
      words = 'a charge in the file has no amount, or belongs to no invoice';
      where = '';
    } else if (code === 'total_off' && /^sheet row/.test(field)) words = 'a total there does not fit the lines above it';
    else if (!line && !/^(sheet row|page) \d/.test(field) && SB_READER_NO_FIELD.includes(code)) where = '';
    kinds.set(words, new Set([...(kinds.get(words) || []), where]));
  }
  const notes = [...kinds].map(([words, set]) => {
    const places = [...set].filter(Boolean);
    if (!places.length) return (words === SB_READER_WORDS.scan ? 'the bill is ' : '') + words;
    return places.slice(0, 20).join(', ') + (places.length > 20 ? ' and ' + (places.length - 20) + ' more' : '') + ': ' + words;
  });
  if (Number(form.rows_without_quantity) > 0) notes.push(form.rows_without_quantity + ' item rows of the Excel file have no quantity and were left out');
  return notes;
}

// One bill out of all its copies. `copies` is [{ file_id, file_name, folders, form }], every copy of one invoice.
// The best copy gives the lines: a readable one before an unreadable one, Excel before PDF, PDF text before a scan.
// What it does not say (Excel prints no total) comes from another copy, only when both have the same goods total. What the
// reader was not sure about there comes along, and a copy that cannot be read is named.
const SB_FROM_COPY = ['total', 'tax_amount', 'due_date', 'invoice_date', 'currency', 'charges', 'discount_total'];
function sbBill(copies) {
  const rank = ({ form }) => (form.outcome === 'read' ? 0 : 100) + { spreadsheet: 0, text: 10, picture: 20 }[form.read_from || 'picture'] + Math.min(9, (form.problems || []).length);
  const sorted = [...copies].sort((a, b) => rank(a) - rank(b) || (a.file_id < b.file_id ? -1 : 1));
  const best = sorted[0];
  const form = JSON.parse(JSON.stringify(best.form));
  const notes = [];
  // What the other files say against this one, or cannot say because nobody can read them.
  const beside = [];
  const goods = sbNum(form.goods_total);
  const has = (f, field) => (field === 'charges' ? f.charges.length > 0 : field === 'discount_total' ? !xbDec.isZero(sbNum(f[field]) || xbDec.zero) : Boolean(f[field]));
  const gaps = SB_FROM_COPY.filter((field) => !has(form, field));
  const gave = new Map();
  const equal = new Map();
  const others = sorted.slice(1).filter((c) => c.form.outcome === 'read');
  for (const other of others) {
    const o = other.form;
    const oGoods = sbNum(o.goods_total);
    if (o.document_type !== form.document_type || (form.currency && o.currency && o.currency !== form.currency) || !goods || !oGoods || xbDec.cmp(goods, oGoods) !== 0) {
      beside.push('the copies of this bill are not the same: ' + best.file_name + ' has goods of ' + (form.currency + ' ' + form.goods_total).trim()
        + ', ' + other.file_name + ' has ' + (o.currency + ' ' + o.goods_total).trim());
      continue;
    }
    const total = [sbNum(form.total), sbNum(o.total)];
    if (total[0] && total[1] && xbDec.cmp(...total) !== 0) {
      beside.push('the copies of this bill have different totals: ' + best.file_name + ' ' + form.total + ', ' + other.file_name + ' ' + o.total);
    }
    if (form.invoice_date && o.invoice_date && form.invoice_date !== o.invoice_date) {
      beside.push('the copies of this bill have different dates: ' + (gave.get('invoice_date') || best).file_name + ' ' + form.invoice_date + ', ' + other.file_name + ' ' + o.invoice_date);
    }
    for (const field of gaps) if (!gave.has(field) && has(o, field)) { form[field] = o[field]; gave.set(field, other); }
    if (!form.supplier_name) form.supplier_name = o.supplier_name;
    const known = form.references.map((r) => sbKey(r.value));
    const more = o.references.filter((r) => !known.includes(sbKey(r.value)));
    form.references.push(...more);
    equal.set(other, more.length > 0);
  }
  for (const copy of others) {
    const o = copy.form;
    const taken = [...gaps.filter((field) => gave.get(field) === copy), ...(equal.get(copy) ? ['references'] : [])];
    // A gap that no copy could fill: the copy that prints something there says so.
    const fields = equal.has(copy) ? [...taken, ...gaps.filter((field) => !gave.has(field))] : [];
    const details = (o.problem_details || []).filter((d) => (SB_READER_ABOUT_READING.includes(d.code) ? !d.line && fields.includes(d.field) : true));
    notes.push(...sbReaderNotes({ ...o, problem_details: details }).map((text) => text + ' (' + copy.file_name + ')'));
    if (taken.length && (o.read_from === 'picture' || (o.problem_details || []).some((d) => d.code === 'scan'))) {
      notes.push('read from a scan (' + copy.file_name + '), check on the bill: ' + taken.map((field) => field.replace(/_/g, ' ')).join(', '));
    }
  }
  if (form.outcome === 'read') {
    const lost = new Map(sorted.filter((c) => c.form.outcome !== 'read').map((c) => [c.md5, c]));
    for (const c of lost.values()) {
      beside.push(sorted.some((o) => o.md5 === c.md5 && o.form.outcome === 'read')
        ? 'a part of ' + c.file_name + ' cannot be read (' + (SB_CANNOT_READ[c.form.reason] || 'check it by hand') + '), so another bill may stand there'
        : 'a copy of this bill cannot be read, look at it yourself: ' + c.file_name);
    }
  }
  const charge = (list) => sbSum(list.map((c) => sbNum(c.amount)));
  const freight = charge(form.charges.filter((c) => c.kind === 'freight'));
  const otherCharges = charge(form.charges.filter((c) => c.kind !== 'freight'));
  const orZero = (text) => (text ? sbNum(text) : xbDec.zero);
  const worked = sbSum([goods, freight, otherCharges, orZero(form.tax_amount), orZero(form.discount_total) && xbDec.neg(xbDec.abs(orZero(form.discount_total)))]);
  const total = sbNum(form.total);
  const off = Boolean(total && worked) && xbDec.cmp(total, worked) !== 0;
  for (const copy of others.filter(({ form: o }) => o.total && (o.problem_details || []).some((d) => d.code === 'total_off' && d.field === 'total'))) {
    // Its total is the one that is used, and the next sentence says that it does not fit.
    if (!(off && gave.get('total') === copy)) notes.push('its total does not fit its lines and charges (' + copy.file_name + ')');
  }
  if (off) {
    notes.push('goods, charges, tax and discount of the bill give ' + sbMoney(worked, form.currency) + ', the printed total is ' + sbMoney(total, form.currency));
  } else if (!worked) notes.push('an amount on the bill could not be read, so its total is not checked');
  if (!total && sorted.some((c) => c.form.outcome === 'read' && c.form.read_from !== 'spreadsheet')) notes.push('the bill has no total that could be read');
  return {
    best, copies: sorted, beside, form, freight, others: otherCharges, goods, total: total || worked,
    notes: [...beside, ...notes, ...(form.outcome === 'read' ? sbReaderNotes(best.form) : [])],
    cells: {
      invoice_no: form.invoice_no, invoice_date: form.invoice_date, due_date: form.due_date, currency: form.currency,
      goods: sbMoney(goods, form.currency), freight: sbMoney(form.charges.some((c) => c.kind === 'freight') ? freight : null, form.currency),
      other_charges: sbMoney(form.charges.some((c) => c.kind !== 'freight') ? otherCharges : null, form.currency),
      discount: sbMoney(sbNum(form.discount_total), form.currency), tax: sbMoney(sbNum(form.tax_amount), form.currency), total: sbMoney(total, form.currency),
    },
  };
}
// An invoice and its credit note may carry the same number: each has its own row.
const sbDocument = (form) => (form.outcome !== 'read' ? '' : form.document_type === 'credit_note' ? 'credit note' : 'invoice');
// The bill prints a name, and the table has none that fits. Without a printed_name the supplier's own name has to stand there.
function sbNameNote(printedName, supplier) {
  const printed = sbName(printedName);
  const own = sbName(supplier.supplier);
  if (!printed || own.includes(printed) || [own, ...supplier.printed].some((name) => name && printed.includes(name))) return '';
  return 'the bill prints "' + sbText(printedName).slice(0, 80) + '", and no printed_name in Stock suppliers says that this is ' + supplier.supplier;
}
// The cells every row starts with, and why a bill cannot be compared (state '' = it can).
function sbHead(bill, suppliers) {
  // Any copy may lie in the supplier's folder; the best copy's reason is shown when none does.
  const tried = bill.copies.map((copy) => sbFindSupplier(copy, bill.form.supplier_name, suppliers));
  const found = tried.find((r) => r.supplier) || tried[0];
  const cells = { supplier: found.supplier ? found.supplier.supplier : sbText(bill.form.supplier_name), document: sbDocument(bill.form), ...bill.cells, file_link: sbLink(bill.best.file_id) };
  let state = '';
  let reason = '';
  if (bill.form.outcome !== 'read') {
    state = 'CANNOT READ';
    reason = 'This file cannot be read: ' + (SB_CANNOT_READ[bill.form.reason] || 'check it by hand') + '. Compare this bill by hand.';
  } else if (bill.form.document_type === 'credit_note') {
    state = 'BY HAND';
    reason = 'This is a credit note. Check and key it by hand.';
  } else if (!found.supplier) {
    state = 'NO SUPPLIER';
    reason = found.reason + ' Add or correct the row there; the next hourly check uses it.';
  }
  return { supplier: found.supplier, cells, state, reason };
}
// Whose bill is this row, when its cell cannot say it? The files that show its number are asked first: another one only joined it.
function sbRowSupplier(copies, number, suppliers) {
  const shows = ({ form }) => Boolean(number) && sbKey(form.invoice_no) === number;
  const found = [...copies.filter(shows), ...copies.filter((copy) => !shows(copy))].map((copy) => sbFindSupplier(copy, copy.form.supplier_name, suppliers)).find((r) => r.supplier);
  return found ? found.supplier.supplier : '';
}
// `read_files` holds one line per copy that was read: <md5 of the file>=<Drive id of its saved reading>@<day>@<Drive id of
// the file>@<its name>@<its bills>. The day is when the file came to Drive or was changed last; 'gone' = this version of it is
// not in Drive any more. The name is written without blanks (as in a web address) and follows the file when it is renamed.
// The bills are all that the file holds, also those of other rows, so a bill that lost its row is noticed (see sbBillMark).
function sbReadFiles(cell) {
  return String(cell || '').split(/\s+/).map((part) => /^([0-9a-f]{32})=([A-Za-z0-9_-]{10,100})(?:@(gone|\d{4}-\d\d-\d\d)@([A-Za-z0-9_-]{10,100})(?:@([^@]*)(?:@([^@]*))?)?)?$/.exec(part)).filter(Boolean)
    .map((m) => ({ md5: m[1], reading_id: m[2], day: m[3] || '', file_id: m[4] || '', file_name: sbUnpackName(m[5] || ''), bills: (m[6] || '').split(',').filter(Boolean).map(sbUnpackName) }));
}
function sbUnpackName(text) {
  try { return decodeURIComponent(text); } catch (error) { return ''; }
}
const sbReadFilesText = (list) => list.map((r) => r.md5 + '=' + r.reading_id + (r.day && r.file_id ? '@' + r.day + '@' + r.file_id + '@' + encodeURIComponent(r.file_name) + '@' + r.bills.map(encodeURIComponent).join(',') : '')).join('\n');
// One bill of a file in `read_files`: its invoice number, with - before a credit note and ~ before one that nobody could read.
const sbBillMark = (form) => (form.outcome !== 'read' ? '~' : form.document_type === 'credit_note' ? '-' : '') + sbKey(form.invoice_no);
// The id of a row is made once, from what it was made for: a supplier and an invoice number, or a file when one of the two
// is not known. It never changes, so it still says which bill a row is about when someone typed over its cells.
const sbRowId = (text) => 'sb-' + apSha256Text(text).slice(0, 12);
const sbBillId = (supplierName, number, credit) => sbRowId(sbName(supplierName) + '|' + number + (credit ? '|credit note' : ''));
const sbFileId = (md5, number, credit) => sbRowId('file|' + md5 + (number ? '|' + number + (credit ? '|credit note' : '') : ''));
// Made for a file whose invoice number nobody knew. Such a row may stand there without a number, every other row lost it.
const sbMadeForFile = (cells) => sbReadFiles(cells.read_files).some((f) => sbText(cells.row_id) === sbFileId(f.md5, '', false));
// The states of a row whose bill nobody could read. Every other row has a `document`.
const SB_UNREAD = ['CANNOT READ', 'FILE GONE', 'SET ASIDE'];
const sbIsCredit = (cells) => sbText(cells.document) === 'credit note' || (!sbText(cells.document) && cells.status === 'BY HAND');
// Nobody looks at this row any more: a person set it aside, or its bill is in AutoCount and older than 90 days.
const sbIsFinished = (cells, nowMs) => cells.set_aside === true || (cells.status === 'IN AUTOCOUNT' && Date.parse(cells.invoice_date) < nowMs - 90 * 24 * 3600000);
// So many saved readings of finished rows are opened in one run, those of the last rows of the tab first.
const SB_LOOK_BACK = 100;
// Which bill is a finished row about, whatever a person typed into it since? Nobody is told of such a slip, so its cells are not
// believed: its row_id says which bill it was made for, and when it cannot (the supplier was renamed, or the row was made for a
// locked file) its files do. Returns { supplier, bills }: `supplier` is null when the row_id does not say it, `bills` are the
// invoice numbers it can be about, with - before a credit note. None: nobody ever knew one. Several: a file holds them all.
function sbAbout(cells, names) {
  const id = sbText(cells.row_id);
  // In a row made for the part of a file that nobody could read, the other bills of that file say nothing.
  const forPart = (f) => f.bills.includes('~') && sbFileId(f.md5, '', false) === id;
  const files = sbReadFiles(cells.read_files).map((f) => ({ md5: f.md5, bills: forPart(f) ? [] : f.bills.map((mark) => mark.replace(/^~/, '')).filter(Boolean) }));
  const typed = sbKey(cells.invoice_no) && (sbIsCredit(cells) ? '-' : '') + sbKey(cells.invoice_no);
  const suppliers = [...new Set([cells.supplier, ...names])].filter((name) => sbName(name));
  for (const bill of new Set(files.flatMap((f) => f.bills))) {
    const [number, credit] = [bill.replace(/^-/, ''), bill.startsWith('-')];
    const supplier = suppliers.find((name) => sbBillId(name, number, credit) === id);
    if (supplier || files.some((f) => sbFileId(f.md5, number, credit) === id)) return { supplier: supplier || null, bills: [bill] };
  }
  // The first file that shows a number is the one the row was made for: a later one may have come by a number that was typed.
  const first = files.find((f) => f.bills.length);
  if (!first || first.bills.includes(typed)) return { supplier: null, bills: typed ? [typed] : [] };
  return { supplier: null, bills: first.bills };
}
// The number of a row fits one of its files, but another row that holds that file too is about that number: then it may have been
// typed over with that of the other bill in the file.
function sbIsDoubled(cells, rows, names) {
  const mark = (sbIsCredit(cells) ? '-' : '') + sbKey(cells.invoice_no);
  const files = new Set(sbReadFiles(cells.read_files).map((f) => f.md5));
  return rows.some((r) => r.cells !== cells && sbReadFiles(r.cells.read_files).some((f) => files.has(f.md5)) && sbAbout(r.cells, names).bills.includes(mark));
}
// Do date, currency and amounts say that this is the very bill of the row? What one of the two does not know says nothing.
function sbSameHead(cells, head) {
  const both = ['invoice_date', 'currency', 'goods', 'total'].filter((name) => sbText(cells[name]) && head[name]);
  return both.some((name) => name !== 'currency') && both.every((name) => sbText(cells[name]) === head[name]);
}
// A saved reading, or null when the file is not one.
function sbParseReading(text, md5) {
  let r = null;
  try { r = JSON.parse(text); } catch (error) { return null; }
  return r && r.schema === SB_READING_SCHEMA && r.md5 === md5 && Array.isArray(r.forms) && r.forms.length && Array.isArray(r.folders) ? r : null;
}
// A thing that lasts is told once when it has lasted `limit` hours, then once a day (in the hour from 09:00).
function sbTellNow(hours, limit, nowMs) {
  return hours >= limit && (hours < limit + 1 || new Date(nowMs + 8 * 3600000).getUTCHours() === 9);
}
// When n8n cannot run a Code step (no free runner, too slow, out of memory), it hands on what the step was given, as if that
// were its result. So a step acts only on a result that looks like the one it waits for.
function sbGiven(items, isResult) {
  const list = items.map((item) => item.json);
  if (!list.length || !list.every(isResult)) throw new Error('SB_STEP_NOT_RUN: a step before this one gave no result');
  return list;
}
// All files of a paged Google Drive list (one item per page). A list that is not complete is never used.
function sbDriveFiles(pages, code) {
  const files = [];
  pages.forEach((page, i) => {
    const body = page && page.statusCode === 200 ? page.body : null;
    if (!body || !Array.isArray(body.files)) throw new Error(code + ': HTTP ' + (page && page.statusCode));
    if (body.incompleteSearch === true || Boolean(body.nextPageToken) !== (i < pages.length - 1)) throw new Error(code + ': the list is not complete');
    files.push(...body.files);
  });
  if (!pages.length) throw new Error(code + ': no answer');
  return files;
}
function sbSettings(settings, ids) {
  for (const name of ids) if (!SB_ID_RE.test(sbText(settings[name])) || /^REPLACE_/.test(settings[name])) throw new Error('SB_SETTINGS: ' + name);
  if (!sbText(settings.bills_tab) || !sbText(settings.suppliers_tab)) throw new Error('SB_SETTINGS: tab name');
}
// The two tabs out of one Sheets batchGet answer.
function sbTabs(answer) {
  if (!answer || answer.statusCode !== 200 || !answer.body || !Array.isArray(answer.body.valueRanges) || answer.body.valueRanges.length !== 2) {
    throw new Error('SB_SHEET_READ: HTTP ' + (answer && answer.statusCode));
  }
  const [bills, suppliers] = answer.body.valueRanges.map((range) => range.values);
  return { bills: sbReadTab(bills, SB_COLUMNS), suppliers: sbSuppliers(sbReadTab(suppliers, SB_SUPPLIER_COLUMNS).rows) };
}
// ==== END xb_stock_bills.js block "bills" ====

// ==== BEGIN xb_stock_bills.js block "find" (generated: edit n8n-workflows/shared/xb_stock_bills.js, then run n8n-workflows/scripts/generate_stock_bills_code.py) ====
// The PDF and Excel files that may be a bill: in a supplier's folder with a fitting name, or anywhere in the inbox.
function sbBillFiles(folders, files, suppliers, inboxId) {
  const parents = new Map(folders.map((f) => [f.id, (f.parents || [])[0] || '']));
  const above = (id) => { const path = []; for (let at = id; at && !path.includes(at); at = parents.get(at) || '') path.push(at); return path; };
  return files.filter((f) => /\.(pdf|xls|xlsx)$/i.test(f.name) && /^[0-9a-f]{32}$/.test(f.md5Checksum || '')).map((f) => ({
    file_id: f.id, file_name: sbText(f.name), md5: f.md5Checksum, folders: above((f.parents || [])[0] || ''),
    since: Math.max(Date.parse(f.createdTime) || 0, Date.parse(f.modifiedTime) || 0),
  })).filter((f) => f.folders.includes(inboxId) || suppliers.some((s) => s.folder_id && f.folders.includes(s.folder_id)
    && (!s.patterns.length || s.patterns.some((p) => f.file_name.toLowerCase().includes(p)))))
    .sort((a, b) => (a.file_id < b.file_id ? -1 : 1));
}
// The saved readings by the md5 of the file: { reading_id, tag }, tag = latest invoice date YYYYMMDD, 'undated' or 'skip'.
// Drive makes a file first and fills it afterwards: an empty one is a save that broke off, so its bill is read again.
function sbReadings(files) {
  const found = new Map();
  for (const f of files) {
    const m = /^([0-9a-f]{32})-(\d{8}|undated|skip)\.json$/.exec(f.name || '');
    if (m && String(f.size) !== '0' && (!found.has(m[1]) || f.createdTime > found.get(m[1]).created)) found.set(m[1], { reading_id: f.id, tag: m[2], created: f.createdTime });
  }
  return found;
}
// Files nobody read yet, each content once. When there are more than fit in one run, the next hour starts further on,
// so files that keep failing never hold up the others.
function sbToRead(files, readings, limit, nowMs) {
  const byContent = new Map();
  for (const f of files.filter((x) => !readings.has(x.md5)).sort((a, b) => (a.md5 < b.md5 ? -1 : 1))) {
    const same = byContent.get(f.md5);
    byContent.set(f.md5, same ? { ...same, folders: [...new Set([...same.folders, ...f.folders])] } : f);
  }
  const open = [...byContent.values()];
  const start = open.length > limit ? (Math.floor(nowMs / 3600000) * limit) % open.length : 0;
  return [...open.slice(start), ...open.slice(0, start)].slice(0, limit);
}
// What is kept of one file: a small JSON text in plain ASCII, and its name. null = the reader was down, read it again later.
function sbReadingFile(file, forms) {
  if (!forms.length || forms.some((f) => !f || !['read', 'cannot_read'].includes(f.outcome))) return null;
  const isBill = (f) => f.outcome !== 'read' || ['invoice', 'credit_note'].includes(f.document_type);
  const text = (kept) => JSON.stringify({ schema: SB_READING_SCHEMA, md5: file.md5, file_id: file.file_id, file_name: file.file_name, folders: file.folders, since: file.since, forms: kept })
    .replace(/[\u007f-\uffff]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
  // Without its number a bill has no row of its own and matches nothing in AutoCount.
  let kept = forms.filter(isBill).map((f) => (f.outcome === 'read' && !sbKey(f.invoice_no) ? { ...f, outcome: 'cannot_read', reason: 'invoice_number_missing', invoice_no: '' } : f));
  const tag = !kept.length ? 'skip' : kept.some((f) => f.outcome !== 'read' || !/^\d{4}-\d\d-\d\d$/.test(f.invoice_date)) ? 'undated'
    : kept.map((f) => f.invoice_date).sort().pop().replace(/-/g, '');
  if (!kept.length) kept = [{ outcome: 'read', document_type: 'other' }];
  let content = text(kept);
  // The saving workflow takes 200,000 bytes. A longer one becomes a row that says so.
  if (content.length > 190000) content = text(kept.map((f) => ({ ...f, outcome: 'cannot_read', reason: 'too_long', lines: [], problem_details: [], references: [] })));
  return { file_name: file.md5 + '-' + tag + '.json', content };
}
// Is this the row of that bill of the file? Its number says so, or its row_id while the number is typed over: that is told by
// the check. A part without a number stands in any row of the file that is no credit note. `about` is what sbAbout says of a
// finished row: nobody hears of a number or a kind typed there, so they count for nothing.
function sbHasBill(cells, md5, mark, about) {
  const credit = mark.startsWith('-');
  const number = mark.replace(/^[-~]/, '');
  // A row that was set aside while nobody could read it never holds a readable bill (see sbPlace).
  if (!mark.startsWith('~') && cells.set_aside === true && !cells.document) return false;
  if (about) return number ? about.bills.length === 1 && about.bills[0] === (credit ? '-' : '') + number : !(about.bills[0] || '').startsWith('-');
  return (sbIsCredit(cells) === credit && (!number || sbKey(cells.invoice_no) === number))
    || (Boolean(number) && [sbBillId(cells.supplier, number, credit), sbFileId(md5, number, credit)].includes(sbText(cells.row_id)));
}
// A day early, because the row may be finished before the next check.
const sbSoonFinished = (cells, nowMs) => sbIsFinished(cells, nowMs + 24 * 3600000);
// Saved readings with a bill that has no row: nobody placed the file yet, or one of its bills lost the row it stood in (it had
// joined a row whose number was wrong, or its row was deleted or typed over). Bills before the start date never make a row.
function sbToPlace(readings, rows, startDate, limit, suppliers, nowMs) {
  const names = suppliers.map((s) => s.supplier);
  const inRows = new Map();
  for (const { cells } of rows) {
    const about = sbSoonFinished(cells, nowMs) ? sbAbout(cells, names) : null;
    for (const { md5, reading_id: id, bills } of sbReadFiles(cells.read_files)) inRows.set(md5 + '=' + id, [...(inRows.get(md5 + '=' + id) || []), { cells, md5, bills, about }]);
  }
  const known = new Set([...inRows].filter(([, list]) => list[0].bills.length && list[0].bills.every((mark) => list.some(({ cells, md5, about }) => sbHasBill(cells, md5, mark, about)))).map(([key]) => key));
  const start = startDate.replace(/-/g, '');
  return [...readings].filter(([md5, r]) => r.tag !== 'skip' && (r.tag === 'undated' || r.tag >= start) && !known.has(md5 + '=' + r.reading_id))
    .map(([md5, r]) => ({ md5, reading_id: r.reading_id, tag: r.tag })).slice(0, limit);
}
// Rows whose supplier is not in the table (any more): it may have been renamed since the last check, which writes the new name.
// Their saved readings are looked at before a new bill is placed. Finished rows keep their old name for good. The one of a finished
// row is looked at only when its row_id does not say whose bill it is: the name in it may have been typed there. What is left out
// takes no bill. The day of a file (its `tag`) is that of its latest bill, so a row of an earlier day may be about another one.
// A finished row whose file was saved again is always looked at when its supplier is in the table no more: only its reading says
// who that is today. `drive` is the list of the shared drive: which file holds which content now.
const sbNameLost = (cells, names) => !names.has(cells.supplier) && cells.status !== 'NO SUPPLIER';
function sbToLookUp(rows, suppliers, toPlace, drive, nowMs) {
  if (!toPlace.length) return [];
  const names = new Set(suppliers.map((s) => s.supplier));
  // 'undated' sorts after every day.
  const latest = toPlace.map((r) => r.tag).sort().pop();
  const mayTake = (cells) => sbText(cells.invoice_date).replace(/-/g, '') <= latest;
  const unsure = (cells) => sbSoonFinished(cells, nowMs) && mayTake(cells) && !sbAbout(cells, names).supplier;
  const again = new Set(drive.filter((f) => toPlace.some((r) => r.md5 === f.md5Checksum)).map((f) => f.id));
  const savedAgain = (cells) => sbSoonFinished(cells, nowMs) && !names.has(sbAbout(cells, names).supplier) && sbReadFiles(cells.read_files).some((f) => again.has(f.file_id));
  const filesOf = (test) => rows.filter(({ cells }) => sbText(cells.row_id) && test(cells)).flatMap(({ cells }) => sbReadFiles(cells.read_files));
  const asked = new Map([...filesOf((cells) => !sbIsFinished(cells, nowMs) && sbNameLost(cells, names)), ...filesOf(unsure).slice(-SB_LOOK_BACK), ...filesOf(savedAgain)]
    .map((f) => [f.md5, { md5: f.md5, reading_id: f.reading_id, look_up: true }]));
  for (const { md5 } of toPlace) asked.delete(md5);
  return [...asked.values()];
}
// Puts each invoice of the new readings into its row: one row per supplier and invoice number, however many copies.
// `files` are the supplier files, `drive` is the whole list of the shared drive: what is in neither, but should be, is gone.
// `older` are the readings that sbToLookUp asked for.
// Returns { added: [cells], changed: [{ row_id, cells }], problems: [code] }. Rows of the Sheet are not changed here.
function sbPlace(newReadings, older, sheetRows, suppliers, files, drive, startDate, nowMs) {
  const { byId, twice } = sbRowsById(sheetRows);
  const names = new Set(suppliers.map((s) => s.supplier));
  const fileNames = new Map(files.map((f) => [f.md5, f.file_name]));
  const rows = [...byId.values()].map(({ cells }) => ({ before: cells, cells: { ...cells }, isNew: false, about: sbSoonFinished(cells, nowMs) ? sbAbout(cells, names) : null }));
  const problems = twice.length ? ['SB_ROW_ID_TWICE'] : [];
  // The supplier of a row under the name it has in the table now. null = the table does not know the name in the row, and no
  // reading of the row that could be opened says whose bill it is: then no bill of a supplier of the table joins it.
  const known = new Map([...older, ...newReadings].map((reading) => [reading.md5, reading]));
  const copiesOf = ({ before }) => sbReadFiles(before.read_files).map((f) => known.get(f.md5)).filter(Boolean)
    .flatMap((reading) => reading.forms.map((form) => ({ ...reading, form })));
  // The number, the kind and the supplier's name of a row. In a finished one a person may have typed over them: see sbAbout.
  const aboutOf = (row) => (sbSoonFinished(row.cells, nowMs) ? row.about : null);
  const numberOf = (row) => (aboutOf(row) ? (row.about.bills.length === 1 ? row.about.bills[0].replace(/^-/, '') : '') : sbKey(row.cells.invoice_no));
  const creditOf = (row) => (aboutOf(row) ? (row.about.bills[0] || '').startsWith('-') : sbIsCredit(row.cells));
  const named = new Map();
  // null = nothing says whose bill this finished row is.
  const nameOf = (row) => {
    const { cells, about } = row;
    if (!aboutOf(row)) return cells.supplier;
    if (about.supplier) return about.supplier;
    if (!named.has(cells.row_id)) {
      const copies = copiesOf(row);
      const printed = copies.length && !names.has(cells.supplier) ? copies.map(({ form }) => sbText(form.supplier_name)).find(Boolean) || '' : null;
      named.set(cells.row_id, sbRowSupplier(copies, numberOf(row), suppliers) || printed);
    }
    return named.get(cells.row_id);
  };
  // A finished row takes no new file while nothing says whose bill it is, or while another number or supplier was or may have been
  // typed over its own: the file gets its own row, and the note there names this one.
  const isShut = (row) => {
    if (!aboutOf(row)) return false;
    const [number, name, own] = [sbKey(row.cells.invoice_no), sbText(row.cells.supplier), nameOf(row)];
    return own === null || (Boolean(number) && (number !== numberOf(row) || sbIsDoubled(row.cells, rows, names))) || (Boolean(name) && name !== own);
  };
  // Nor does it take the bill of another name, also when the table does not know that name: nobody would hear of it.
  const isOther = (row, head) => Boolean(aboutOf(row) && sbName(nameOf(row)) && sbName(head.cells.supplier)) && sbName(nameOf(row)) !== sbName(head.cells.supplier);
  const asked = new Map();
  // When a reading of a finished row prints the row's own name, only such readings say whose bill it is: the row may hold a copy
  // of another supplier's bill too.
  const supplierOf = (row) => {
    const name = nameOf(row);
    if (row.isNew || !sbNameLost({ ...row.cells, supplier: name }, names)) return name;
    if (!asked.has(row.cells.row_id)) {
      const copies = copiesOf(row);
      const own = copies.filter(({ form }) => sbText(form.supplier_name) === sbText(name));
      asked.set(row.cells.row_id, sbRowSupplier(aboutOf(row) && own.length ? own : copies, sbKey(row.before.invoice_no), suppliers)
        || (!sbText(name) || own.length ? name : null));
    }
    return asked.get(row.cells.row_id);
  };
  // Is this the bill of the row? The numbers are the same already. Two known suppliers must be one, and two printed names that
  // nobody knows too. Otherwise another date or currency says no and the same date says yes. Without a date, a copy nobody could
  // read is taken for a copy of the bill, and an invoice of a known supplier for the one that an unreadable row waits for.
  // Two suppliers that nobody knows are never taken for one without such a sign.
  const fits = (row, head, readable) => {
    const supplier = head.supplier ? head.supplier.supplier : '';
    const own = supplierOf(row);
    if (supplier && own === null) return false;
    const inTable = names.has(own);
    const known = inTable && row.cells.status !== 'NO SUPPLIER';
    if (supplier && (known || (inTable && !readable))) return own === supplier;
    if (!known && !supplier && sbName(nameOf(row)) && sbName(nameOf(row)) === sbName(head.cells.supplier)) return true;
    if (['invoice_date', 'currency'].some((name) => row.cells[name] && head.cells[name] && row.cells[name] !== head.cells[name])) return false;
    if (row.cells.invoice_date && head.cells.invoice_date) return true;
    if (!known && !supplier) return false;
    return !readable || (!known && !row.cells.document);
  };
  // May this be a bill of the row's supplier at all? A supplier of the table is named by the table, any other one by the bill. A
  // name that is in the table no more may be this supplier's old one. In a finished row nobody would hear of a mistake, so there
  // the readings of the row have to say so: they show the same supplier today, or print the same name when the table has none.
  const samePlace = (row, { supplier }, printedName) => {
    const name = nameOf(row);
    const [own, printed] = [sbName(name), sbName(printedName)];
    if (aboutOf(row) && own && !names.has(name)) return supplier ? supplierOf(row) === supplier.supplier : !printed || copiesOf(row).some(({ form }) => sbName(form.supplier_name) === printed);
    if (row.cells.status === 'NO SUPPLIER' || aboutOf(row)) return !own || !printed || printed.includes(own);
    const now = supplierOf(row);
    if (supplier && now === null) return false;
    return !names.has(now) || (supplier ? now === supplier.supplier : !printed);
  };
  const sameHead = ({ cells }, head) => sbSameHead(cells, head.cells);
  const dayOf = (ms) => (ms ? new Date(ms).toISOString().slice(0, 10) : '');
  const attach = (row, reading) => {
    const line = { md5: reading.md5, reading_id: reading.reading_id, day: dayOf(reading.since), file_id: reading.file_id, file_name: reading.file_name, bills: marks.get(reading) };
    const files = sbReadFiles(row.cells.read_files);
    row.cells.read_files = sbReadFilesText(files.some((r) => r.md5 === reading.md5) ? files.map((r) => (r.md5 === reading.md5 ? line : r)) : [...files, line]);
  };
  const bills = newReadings.flatMap((reading) => reading.forms.map((form) => {
    const bill = sbBill([{ file_id: reading.file_id, file_name: reading.file_name, folders: reading.folders, form }]);
    return { reading, form, head: sbHead(bill, suppliers) };
  })).filter(({ form }) => !(form.outcome === 'read' && form.invoice_date && form.invoice_date < startDate));
  const marks = new Map(newReadings.map((reading) => [reading, [...new Set(bills.filter((b) => b.reading === reading).map(({ form }) => sbBillMark(form)))]]));
  // Readable copies first, so an unreadable copy finds the row of its invoice.
  const order = ({ form }) => (form.outcome !== 'read' ? 2 : form.read_from === 'spreadsheet' ? 0 : 1);
  bills.sort((a, b) => order(a) - order(b) || (a.reading.md5 < b.reading.md5 ? -1 : 1));
  for (const { reading, form, head } of bills) {
    const start = { ...head.cells, status: head.state || 'CHECK', result: head.reason || 'Not compared yet' };
    const readable = form.outcome === 'read';
    const number = sbKey(form.invoice_no);
    const credit = head.cells.document === 'credit note';
    // A credit note and everything else never share a row: an invoice that nobody could read would be hidden there. Nor does a
    // readable bill join a row that was set aside before anybody could read its bill: nobody would hear of it.
    const own = rows.filter((r) => creditOf(r) === credit && !(readable && r.cells.set_aside === true && !r.cells.document));
    // Nor does a file that nobody could read join a finished row: nobody would see it there.
    const finished = (r) => sbSoonFinished(r.cells, nowMs);
    const open = own.filter((r) => !finished(r));
    const pool = readable ? [...open, ...own.filter(finished)] : open;
    const reads = (r, test) => sbReadFiles(r.cells.read_files).some(test);
    const sameContent = (f) => f.md5 === reading.md5;
    const sameFile = (f) => f.file_id === reading.file_id;
    const sameBill = (r) => numberOf(r) === number;
    const noNumber = (r) => (aboutOf(r) ? !r.about.bills.length : !sbKey(r.cells.invoice_no)) && sbMadeForFile(r.cells);
    // This file, or an older version of it, was this very bill already. A locked file only joined the row by the number in its
    // name: when it can be read, it may be the bill of somebody else.
    const wasThis = (f) => f.bills.includes((credit ? '-' : '') + number);
    // A row with another name, that is in the table no more, may still be this supplier's (renamed after the row was finished):
    // only its own file, saved again, joins it then.
    const belongs = (r) => !isShut(r) && ((!isOther(r, head) && fits(r, head, readable))
      || (!(isOther(r, head) && names.has(nameOf(r))) && samePlace(r, head, form.supplier_name)
        && reads(r, (f) => sameFile(f) && (!r.cells.document || wasThis(f)))));
    const name = head.supplier ? head.supplier.supplier : form.supplier_name;
    // Without any name the number says nothing about whose bill it is, so the row is made for this file.
    let id = number && sbName(name) ? sbBillId(name, number, credit) : sbFileId(reading.md5, number, credit);
    let row;
    if (number) {
      row = own.find((r) => sameBill(r) && reads(r, (f) => sameContent(f) && (wasThis(f) || belongs(r))))
        || own.find((r) => noNumber(r) && reads(r, sameContent))
        // Nobody looks at a finished row, so only the very same bill goes there. An open row tells when its copies differ; it
        // comes first when it shows the same bill, or waits for one that can be read.
        || pool.find((r) => sameBill(r) && belongs(r) && (!readable || sameHead(r, head) || (!finished(r) && !r.cells.document)))
        || open.find((r) => sameBill(r) && belongs(r))
        // The row that was made for this very bill, when it was never read or lost its number.
        || pool.find((r) => r.cells.row_id === id && !(r.cells.document && sbKey(r.cells.invoice_no)) && (!finished(r) || sameHead(r, head)))
        // A row nobody could read, whose file was replaced or holds this number in its name: the readable copy takes it over.
        || (readable && !credit && pool.find((r) => r.cells.status === 'CANNOT READ' && noNumber(r) && samePlace(r, head, form.supplier_name)
          && reads(r, (f) => sameFile(f) || sbNameHas(fileNames.get(f.md5), form.invoice_no))));
      if (!row && rows.some((r) => finished(r) && r.cells.row_id === id)) id = sbFileId(reading.md5, number, credit);
    } else {
      row = own.find((r) => reads(r, sameContent)) || pool.find((r) => reads(r, sameFile));
      const byName = pool.filter((r) => r.cells.invoice_no && samePlace(r, head, form.supplier_name) && sbNameHas(reading.file_name, r.cells.invoice_no));
      if (!row && byName.length === 1) row = byName[0];
    }
    if (row) {
      attach(row, reading);
      // A copy that prints no supplier says nothing about the one of the row.
      const kept = !start.supplier ? { supplier: row.cells.supplier } : {};
      if (readable && !(row.cells.invoice_no && row.cells.document)) Object.assign(row.cells, start, kept);
      continue;
    }
    if (twice.includes(id) || rows.some((r) => r.cells.row_id === id)) { problems.push('SB_ROW_ID_TAKEN'); continue; }
    const blank = Object.fromEntries(SB_COLUMNS.filter((name) => !SB_PEOPLE.includes(name)).map((name) => [name, '']));
    const added = { before: null, isNew: true, cells: { ...blank, row_id: id, ...start } };
    attach(added, reading);
    rows.push(added);
  }
  // A file that was read again and now shows a bill of another row is let go by the rows that knew its older reading.
  const newest = new Map(newReadings.map((r) => [r.md5, r.reading_id]));
  for (const { cells } of rows) {
    const known = sbReadFiles(cells.read_files);
    const kept = known.filter((f) => !newest.has(f.md5) || newest.get(f.md5) === f.reading_id);
    if (kept.length && kept.length < known.length) cells.read_files = sbReadFilesText(kept);
  }
  // Which copies are still there? The search sees files that are new or changed in the last 120 days and since the start
  // date. One that must be seen and is not was deleted or replaced. A day is left out at the edge, to be sure. A file that is
  // seen with other content was replaced, however old it is.
  const seenFrom = Math.max(Date.parse(startDate + 'T00:00:00+08:00'), nowMs - 120 * 24 * 3600000) + 24 * 3600000;
  const listed = new Map();
  for (const f of drive) if (f.md5Checksum) listed.set(f.md5Checksum, [...(listed.get(f.md5Checksum) || []), f]);
  const contentOf = new Map(drive.map((f) => [f.id, f.md5Checksum]));
  for (const row of rows) {
    const before = sbReadFiles(row.cells.read_files);
    const after = before.map((r) => {
      const there = listed.get(r.md5);
      const replaced = contentOf.get(r.file_id) && contentOf.get(r.file_id) !== r.md5;
      if (!there) return replaced || Date.parse(r.day) > seenFrom ? { ...r, day: 'gone' } : r;
      const since = Math.min(...there.map((f) => Math.max(Date.parse(f.createdTime) || 0, Date.parse(f.modifiedTime) || 0)));
      const file = there.find((f) => f.id === r.file_id) || there[0];
      return { ...r, day: dayOf(since), file_id: file.id, file_name: sbText(file.name) || r.file_name };
    });
    const live = after.filter((r) => r.day !== 'gone');
    row.cells.read_files = sbReadFilesText(after);
    // The linked file may stand there twice: as it is, and as an older version that is gone.
    const linked = after.filter((r, i) => before[i].file_id && before[i].file_id === sbLinkId(row.cells.file_link));
    // It was deleted: the next file that shows this bill. When none is left, the check still compares the old reading, so the link
    // stays as it is and the files nobody can read are named as copies. The row of a bill nobody could read takes what is left.
    const number = numberOf(row);
    const shows = (r) => Boolean(number) && r.bills.includes(number);
    const now = linked.length ? linked.find((r) => r.day !== 'gone') || live.find(shows) || (linked.some(shows) ? null : live[0]) : null;
    if (now && now.file_id) row.cells.file_link = sbLink(now.file_id);
    // Every other file with the same content, or read for the same row, is named as a copy.
    const own = new Set(live.map((r) => r.md5));
    const old = live.some((r) => !listed.has(r.md5));
    const lines = new Map(String(row.cells.other_copies || '').split('\n').filter(Boolean).map((line) => [sbLinkId(line), line])
      .filter(([id]) => (contentOf.has(id) ? own.has(contentOf.get(id)) : old)));
    for (const f of files) if (own.has(f.md5)) lines.set(f.file_id, f.file_name + ' ' + sbLink(f.file_id));
    lines.delete(sbLinkId(row.cells.file_link));
    row.cells.other_copies = [...lines.values()].join('\n');
  }
  return {
    added: rows.filter((r) => r.isNew).map((r) => r.cells), problems: [...new Set(problems)],
    changed: rows.filter((r) => !r.isNew).map((r) => ({ row_id: r.cells.row_id,
      cells: Object.fromEntries(Object.entries(r.cells).filter(([name, value]) => value !== r.before[name])) })).filter((r) => Object.keys(r.cells).length),
  };
}
// Rows for new bills go under the last row with a row_id. Anything a person typed there stops the run.
function sbFreeRows(rows, count) {
  const last = rows.reduce((at, { row, cells }) => (sbText(cells.row_id) ? row : at), 1);
  const taken = rows.filter(({ row }) => row > last && row <= last + count).some(({ cells }) => Object.values(cells).some((v) => v !== '' && v !== false));
  if (taken) throw new Error('SB_ROW_NOT_EMPTY: row ' + (last + 1));
  return Array.from({ length: count }, (_, i) => last + 1 + i);
}
// ==== END xb_stock_bills.js block "find" ====

// ==== BEGIN xb_stock_bills.js block "compare" (generated: edit n8n-workflows/shared/xb_stock_bills.js, then run n8n-workflows/scripts/generate_stock_bills_code.py) ====
// AutoCount's purchase file, ready for looking things up. Units that arrived are quantity plus free quantity.
function sbAutoCount(file) {
  if (!file || file.schema !== 'xb.ac2.purchase_documents' || file.schema_version !== 1 || !['orders', 'receipts', 'invoices'].every((k) => Array.isArray(file[k]))
    || !Number.isFinite(Date.parse(file.as_at_local))) throw new Error('SB_AC_FILE: not the purchase documents file');
  const byKey = (docs) => new Map(docs.map((d) => [String(d.key), d]));
  const lineKey = (doc, line) => doc + '/' + line;
  // Which invoices bill which receipt line.
  const billedBy = new Map();
  for (const invoice of file.invoices) {
    for (const line of invoice.lines) {
      for (const source of line.sources || []) {
        if (source.kind !== 'GR') continue;
        const at = lineKey(source.key, source.line);
        billedBy.set(at, [...(billedBy.get(at) || []), { invoice, quantity: sbNum(source.quantity), free: sbNum(source.free_quantity) }]);
      }
    }
  }
  return { orders: file.orders, receipts: file.receipts, invoices: file.invoices, order: byKey(file.orders), receipt: byKey(file.receipts), lineKey, billedBy };
}
// AutoCount's item list: by code, by barcode and by the words of its description (the supplier's own item number is one).
function sbItems(file, ac) {
  if (!file || file.schema !== 'xb.ac2.stock_item_index' || !Array.isArray(file.items) || !Array.isArray(file.item_fields)) throw new Error('SB_AC_FILE: not the stock item file');
  const at = Object.fromEntries(['code', 'description', 'barcode'].map((name) => [name, file.item_fields.indexOf(name)]));
  if (at.code < 0 || at.description < 0) throw new Error('SB_AC_FILE: item fields');
  const asOf = Date.parse(file.as_of_local);
  if (!file.items.length || !Number.isFinite(asOf)) throw new Error('SB_AC_FILE: the stock item file is empty or has no date');
  const items = new Map();
  const byCode = new Map();
  const byWord = new Map();
  const put = (map, key, code) => { if (key) map.set(key, (map.get(key) || new Set()).add(code)); };
  const stock = new Set(file.items.map((row) => sbText(row[at.code])));
  const add = (code, description, barcode) => {
    if (!code || items.has(code)) return;
    const words = sbWords(description + ' ' + code);
    items.set(code, { code, description, words });
    put(byCode, sbCode(code), code);
    put(byCode, sbCode(barcode), code);
    for (const word of new Set(words)) put(byWord, word, code);
  };
  for (const row of file.items) add(sbText(row[at.code]), sbText(row[at.description]), at.barcode < 0 ? '' : sbText(row[at.barcode]));
  // An item that is newer than the list still counts when it stands on an order or a receipt.
  for (const doc of [...ac.orders, ...ac.receipts]) for (const line of doc.lines) add(sbText(line.item), '', '');
  return { items, byCode, byWord, stock, asOf };
}
const sbWords = (text) => sbText(text).normalize('NFKC').toUpperCase().split(/[^\p{L}\p{N}]+/u).filter(Boolean);
const sbCode = (text) => sbText(text).toUpperCase().replace(/^0+(?=\d)/, '');
// The AutoCount items one bill line can mean: { codes, exact }. No code = not in AutoCount. exact = false: only the style fits.
function sbFindItem(line, index, onDocuments) {
  const bySomeCode = line.barcode ? [...(index.byCode.get(sbCode(line.barcode)) || [])] : [];
  if (bySomeCode.length === 1) return { codes: bySomeCode, exact: true };
  const number = sbWords(line.supplier_item);
  if (number.join('').length < 4) return { codes: bySomeCode, exact: false };
  const inOrder = (words) => words.some((_, i) => number.every((word, j) => words[i + j] === word));
  let codes = [...(index.byWord.get(number[0]) || [])].filter((code) => inOrder(index.items.get(code).words));
  // An item whose code is a barcode would have been found by the bill's barcode: this one is another colour or size.
  if (line.barcode) codes = codes.filter((code) => !/^\d{8,14}$/.test(code));
  const direct = index.byCode.get(sbCode(line.supplier_item));
  if (direct && direct.size === 1) return { codes: [...direct], exact: true };
  let confirmed = true;
  for (const text of [line.colour, line.size]) {
    const words = sbWords(text);
    if (!words.length) continue;
    const left = codes.filter((code) => words.every((word) => index.items.get(code).words.includes(word)));
    if (left.length) codes = left; else confirmed = false;
  }
  if (codes.length > 1) {
    const near = codes.filter((code) => onDocuments.has(code));
    if (near.length) { codes = near; confirmed = false; }
  }
  return { codes, exact: codes.length === 1 && confirmed };
}

const sbUnits = (line) => sbSum([sbNum(line.quantity), sbNum(line.free_quantity)]);
const sbShow = (d) => (d ? xbDec.text(d) : 'unknown');
const sbSame = (a, b) => Boolean(a && b) && xbDec.cmp(a, b) === 0;
const sbList = (docs) => docs.map((d) => d.number).join(', ');
// a / b as text, for people only; every comparison is done without dividing.
function sbEach(amount, units, currency) {
  if (!amount || !units || xbDec.isZero(units)) return 'unknown';
  const places = sbPlaces(currency) + 2;
  const s = Math.max(amount.s, units.s);
  const top = amount.u * 10n ** BigInt(s - amount.s + places) * 2n;
  const bottom = units.u * 10n ** BigInt(s - units.s);
  const q = top / bottom;
  const text = xbDec.text(xbDec.make((q + (q < 0n ? -1n : 1n)) / 2n, places), sbPlaces(currency));
  return text;
}
// Do two prices per unit differ by more than half a cent (half a yen)?
function sbPricesDiffer(a, aUnits, b, bUnits, currency) {
  const apart = xbDec.abs(xbDec.sub(xbDec.mul(a, bUnits), xbDec.mul(b, aUnits)));
  return xbDec.cmp(apart, xbDec.mul(xbDec.parse(sbPlaces(currency) ? '0.005' : '0.5'), xbDec.abs(xbDec.mul(aUnits, bUnits)))) > 0;
}
const sbTiny = (d, currency) => xbDec.cmp(xbDec.abs(d), xbDec.parse(sbPlaces(currency) ? '0.05' : '5')) <= 0;

// The numbers in a text as people and papers write them, whole and in parts.
const sbNumbers = (text, marks = /[\s,;&]+/) => [sbKey(text), ...String(text || '').split(marks).map(sbKey).filter((t) => t.length >= 5)].filter((t) => t.length >= 4 && /\d/.test(t));
const sbNumbersOf = (doc) => new Set([doc.number, doc.supplier_reference, doc.reference, doc.description].flatMap((text) => sbNumbers(text, /[\s,;&/]+/)));
// Every number printed on the bill, each as its list of spellings. `order`: it is said to be one of our orders.
const sbPrinted = (form) => [{ text: form.invoice_no, order: false },
  ...form.references.map((r) => ({ text: r.value, order: /\bp\W?o\b|purchase|(your|customer\W?s?)\W+(order|ref)/i.test(r.label || '') })),
  ...form.lines.map((l) => ({ text: l.order_ref, order: true }))].map((n) => ({ ...n, words: sbNumbers(n.text) })).filter((n) => n.words.length);
// How sure is it that these receipts are the bill's? The same is said before and after the invoice is keyed, so an approval stays.
function sbMatchNotes(form, supplier, ac, receipts, orders, typed) {
  const printed = sbPrinted(form);
  const words = new Set(printed.flatMap((n) => n.words));
  const named = (doc) => [...sbNumbersOf(doc)].some((word) => words.has(word));
  const notes = [];
  const loose = sbText(typed) ? [] : receipts.filter((r) => !named(r)
    && !orders.some((o) => named(o) && r.lines.some((l) => (l.sources || []).some((s) => s.kind === 'PO' && String(s.key) === String(o.key)))));
  if (loose.length) {
    notes.push('no number on the bill names ' + sbList(loose) + ', only the items fit'
      + loose.filter((r) => sbText(r.supplier_reference)).map((r) => '; ' + r.number + ' carries the number ' + sbText(r.supplier_reference)).join(''));
  }
  const known = new Set([...ac.receipts, ...ac.orders].filter((d) => d.supplier_code === supplier.creditor_code).flatMap((d) => [...sbNumbersOf(d)]));
  // Suppliers print many numbers of their own. One that is unknown matters when it should be our order, or when nothing else fits.
  const unknown = printed.slice(sbKey(form.invoice_no) ? 1 : 0).filter((n) => (n.order || loose.length) && sbKey(n.text) !== sbKey(form.invoice_no) && !n.words.some((word) => known.has(word)));
  const list = [...new Map(unknown.map((n) => [sbKey(n.text), sbText(n.text)])).values()];
  if (list.length) {
    notes.push(list.slice(0, 20).join(', ') + (list.length > 20 ? ' and ' + (list.length - 20) + ' more' : '') + (list.length > 1 ? ' are' : ' is')
      + " printed on the bill, but on no order or receipt of this supplier in AutoCount's file");
  }
  return notes;
}

// Receipts that carry a number of the bill too, but are billed already on other invoices: the bill of a first delivery that
// comes again under a new number looks like the bill of the second one. `skip` holds the invoices that do not count, and what
// was keyed after the bill's own `invoice` does not count either: a finished bill never changes by the deliveries after it.
function sbBilledAlready(form, supplier, ac, receipts, invoice, skip) {
  const printed = sbPrinted(form);
  const notYet = (other) => skip.has(other) || Boolean(invoice && [invoice, other].every((d) => /^\d{1,18}$/.test(String(d.key))) && BigInt(other.key) > BigInt(invoice.key));
  const list = ac.receipts.filter((r) => r.supplier_code === supplier.creditor_code && !receipts.includes(r)).sort((a, b) => (a.number > b.number ? -1 : 1)).flatMap((r) => {
    const words = sbNumbersOf(r);
    const same = [...new Map(printed.filter((n) => n.words.some((word) => words.has(word))).map((n) => [sbKey(n.text), sbText(n.text)])).values()];
    if (!same.length) return [];
    const billed = [...new Set(r.lines.flatMap((l) => (ac.billedBy.get(ac.lineKey(r.key, l.key)) || []).map((b) => b.invoice)))];
    const later = new Set(billed.filter(notYet));
    const before = billed.filter((d) => !later.has(d));
    if (!before.length || sbIsOpen(r, ac, later)) return [];
    return [same.join(', ') + ' also stands on ' + r.number + ', which is already billed on ' + sbList(before) + ': check that this is not the same bill again'];
  });
  return list.length > 5 ? [...list.slice(0, 5), list.length - 5 + ' more receipts that are billed already carry a number of this bill'] : list;
}

// The receipt numbers a person typed. "gr 000002" with a space is one number: letters without a digit belong to what follows.
function sbTyped(typed, receipts) {
  return String(typed || '').split(/[,;\n]+/).map(sbText).filter(Boolean).flatMap((part) => {
    if (receipts.some((r) => sbKey(r.number) === sbKey(part))) return [part];
    return part.replace(/(?<=^|\s)(\D\S*) (?=\S*\d)/g, (all, letters) => (/\d/.test(letters) ? all : letters + '\u00a0')).split(' ').map((name) => name.replace(/\u00a0/g, ' '));
  });
}

// Which receipts belong to this bill? Returns { receipts, orders } or { stop: 'CANNOT MATCH' | 'WAITING FOR GOODS', reason }.
// Nothing is guessed: two possible receipts, or none, are for a person, who types the receipt numbers in use_receipts.
function sbFindReceipts(bill, supplier, ac, typed, billItems) {
  const mine = (docs) => docs.filter((d) => d.supplier_code === supplier.creditor_code);
  const receipts = mine(ac.receipts);
  const orders = mine(ac.orders);
  const cannot = (reason) => ({ stop: 'CANNOT MATCH', reason: reason + ' Type the right receipt numbers in use_receipts.' });
  const orderKeys = (receipt) => new Set(receipt.lines.flatMap((l) => (l.sources || []).filter((s) => s.kind === 'PO').map((s) => String(s.key))));
  const done = (chosen, moreOrders = []) => {
    const list = [...new Map(chosen.map((r) => [String(r.key), r])).values()].sort((a, b) => (a.number < b.number ? -1 : 1));
    const keys = new Set([...list.flatMap((r) => [...orderKeys(r)]), ...moreOrders.map((o) => String(o.key))]);
    return { receipts: list, orders: [...keys].map((k) => ac.order.get(k)).filter(Boolean).sort((a, b) => (a.number < b.number ? -1 : 1)) };
  };

  // 1. AutoCount already has this invoice: the receipts it was made from.
  const number = sbKey(bill.form.invoice_no);
  const keyed = mine(ac.invoices).filter((d) => number && sbKey(d.supplier_reference) === number);
  if (keyed.length > 1) return { stop: 'CANNOT MATCH', reason: 'AutoCount has this invoice number more than once: ' + sbList(keyed) + '. Was it keyed twice?', invoice: null };
  const invoice = keyed[0] || null;
  const from = invoice ? invoice.lines.flatMap((l) => l.sources || []).filter((s) => s.kind === 'GR').map((s) => ac.receipt.get(String(s.key))).filter(Boolean) : [];
  if (from.length) return { invoice, ...done(from) };
  // 2. The receipt numbers a person typed.
  const names = sbTyped(typed, receipts);
  if (names.length) {
    const hits = names.map((name) => receipts.filter((r) => sbKey(r.number) === sbKey(name)));
    const wrong = names.filter((_, i) => hits[i].length !== 1);
    if (wrong.length) return { invoice, ...cannot('No goods receipt ' + wrong.join(', ') + ' of this supplier in AutoCount.') };
    return { invoice, ...done(hits.flat()) };
  }
  // 3. Every number printed on the bill, against the numbers and references of receipts and orders.
  const receiptKeys = receipts.map((r) => [r, sbNumbersOf(r), sbIsOpen(r, ac, null)]);
  const orderKeysList = orders.map((o) => [o, sbNumbersOf(o)]);
  const printed = [...new Set(sbPrinted(bill.form).flatMap((n) => n.words))];
  const itsOwn = sbNumbers(bill.form.invoice_no);
  const namedByBill = receiptKeys.some(([, keys]) => itsOwn.some((word) => keys.has(word)));
  const chosen = [];
  const known = [];
  for (const word of printed) {
    const all = receiptKeys.filter(([, keys]) => keys.has(word));
    let hits = all.filter(([, , isOpen]) => isOpen).map(([r]) => r);
    if (!hits.length && !(all.length && namedByBill)) {
      // Not on a receipt that is open: the order with this number leads to its receipt. Staff may have noted the number on
      // the first delivery only, which is billed already. When nothing else came, that one is shown.
      const of = orderKeysList.filter(([, keys]) => keys.has(word)).map(([o]) => o);
      const came = receiptKeys.filter(([r, , isOpen]) => isOpen && of.some((o) => orderKeys(r).has(String(o.key)))).map(([r]) => r);
      if (!all.length || came.length) {
        if (of.length > 1) return { invoice, ...cannot('The number ' + word + ' stands on more than one order: ' + sbList(of) + '.') };
        if (!of.length) continue;
        known.push(of[0]);
        hits = came;
      }
    }
    if (!hits.length) hits = all.map(([r]) => r);
    if (hits.length > 1) return { invoice, ...cannot('More than one goods receipt fits the number ' + word + ': ' + sbList(hits) + '.') };
    chosen.push(...hits);
  }
  if (chosen.length) return { invoice, ...done(chosen, known) };
  if (known.length) {
    return { invoice, stop: 'WAITING FOR GOODS', reason: 'Nothing is received yet on ' + sbList(done([], known).orders) + '.', orders: done([], known).orders };
  }
  // 4. Receipts of this supplier that are not billed yet and hold the same items.
  const shares = receiptKeys.filter(([, , isOpen]) => isOpen).map(([r]) => {
    const codes = new Set(r.lines.map((l) => sbText(l.item)));
    return { receipt: r, hits: billItems.map((set, i) => (set.some((code) => codes.has(code)) ? i : -1)).filter((i) => i >= 0) };
  }).filter(({ hits }) => hits.length);
  if (!shares.length) return { invoice, ...cannot('No goods receipt in AutoCount fits this bill yet.') };
  const all = new Set(shares.flatMap(({ hits }) => hits));
  const best = shares.filter(({ hits }) => hits.length === all.size && hits.length * 2 >= billItems.length);
  if (shares.length === 1 && best.length === 1) return { invoice, ...done([best[0].receipt]) };
  return { invoice, ...cannot((shares.length > 1 ? 'More than one goods receipt could belong to this bill: ' : 'Only a small part of this bill is on ')
    + shares.map(({ receipt }) => receipt.number).sort().join(', ') + '.') };
}
// What of a receipt line is there for this bill: all units, paid units and free units that no other invoice bills.
// `mine` holds the AutoCount invoices whose units still count as there.
function sbLeft(line, receipt, ac, mine) {
  const own = mine ? (ac.billedBy.get(ac.lineKey(receipt.key, line.key)) || []).filter((b) => mine.has(b.invoice)) : [];
  const less = (total, billed, mine) => { const b = sbNum(billed); const o = sbSum(mine); return total && b && o ? xbDec.add(xbDec.sub(total, b), o) : null; };
  const paid = less(sbNum(line.quantity), line.billed, own.map((b) => b.quantity));
  const free = less(sbNum(line.free_quantity), line.billed_free, own.map((b) => b.free));
  return { all: sbSum([paid, free]), paid, free };
}
// Is anything of this receipt left to bill?
const sbIsOpen = (receipt, ac, mine) => receipt.lines.some((l) => { const left = sbLeft(l, receipt, ac, mine).all; return !left || xbDec.cmp(left, xbDec.zero) > 0; });

// Compares one bill. Returns { status, reason, say, claims, orders, receipts, invoice, invoiceProblems, canApprove }.
// `say` holds the differences by group. `claims` is what the bill takes of each receipt, for sbShared.
// `say` depends only on the bill, the orders and the receipts: an AutoCount invoice that agrees changes nothing.
// `later` holds other AutoCount invoices that are left out, as if they were not keyed yet.
// `facts` is what sbPosting builds the posting plan from: the groups that the bill bills, its charges and the lines nobody found.
function sbCompare(bill, supplier, ac, index, typed, gstPercent, later = new Set()) {
  const { form } = bill;
  const currency = form.currency;
  const amountOf = (line) => sbNum(supplier.tax_expected ? line.amount_before_tax : line.amount);
  const onDocuments = new Set([...ac.receipts, ...ac.orders].filter((d) => d.supplier_code === supplier.creditor_code).flatMap((d) => d.lines.map((l) => sbText(l.item))));
  const found = form.lines.map((line) => ({ line, ...sbFindItem(line, index, onDocuments) }));
  const match = sbFindReceipts(bill, supplier, ac, typed, found.map((f) => f.codes));
  const { invoice } = match;
  const say = { Units: [], Price: [], Items: [], Money: [], Trust: [] };
  const claims = [];
  const facts = { groups: [], charges: [], missing: [] };
  const out = { orders: match.orders || [], receipts: match.receipts || [], invoice, invoiceProblems: [], say, claims, facts, canApprove: false };
  if (invoice) out.invoiceProblems = sbInvoiceProblems(bill, supplier, invoice, amountOf);
  if (match.stop) return { ...out, say: { ...say, Trust: bill.beside }, status: match.stop, reason: match.reason };

  const { receipts, orders } = match;
  const mine = new Set([invoice, ...later]);
  const names = sbList(receipts);
  const lineName = ({ line }) => sbText([line.supplier_item || line.barcode || line.description || 'line ' + line.no, line.colour, line.size].filter(Boolean).join(' ')).slice(0, 80);

  // Bill lines and AutoCount items that belong together form one group, so a style is compared as a whole.
  const parent = new Map();
  const root = (x) => { let at = x; while (parent.get(at) !== at) at = parent.get(at); return at; };
  const join = (codes) => codes.forEach((code) => { if (!parent.has(code)) parent.set(code, code); parent.set(root(code), root(codes[0])); });
  found.forEach(({ codes }) => join(codes));
  // `free` is what no AutoCount invoice bills, `left` also counts what this bill's own invoice took.
  const receiptLines = receipts.flatMap((r) => r.lines.map((line) => ({ doc: r, line, code: sbText(line.item), key: ac.lineKey(r.key, line.key), left: sbLeft(line, r, ac, mine), free: sbLeft(line, r, ac, later).all })));
  const orderLines = orders.flatMap((o) => o.lines.map((line) => ({ doc: o, line, code: sbText(line.item) })));

  // Freight and other charges: is there a receipt line for the same amount that is no goods? Goods are what the bill names,
  // what stands in the item list (it holds stock items only), and anything that came in more than one piece.
  const one = (line) => { const units = sbUnits(line); return !units || sbSame(units, xbDec.parse('1')); };
  const spare = receiptLines.filter(({ code, line, left }) => !parent.has(code) && !index.stock.has(code) && one(line)
    && sbNum(line.amount) && !xbDec.isZero(sbNum(line.amount)) && !(left.all && xbDec.isZero(left.all)));
  const used = new Set();
  for (const charge of form.charges) {
    const amount = sbNum(charge.amount);
    if (amount && xbDec.isZero(amount)) continue;
    const fitting = spare.filter((l) => sbSame(amountOf(l.line), amount));
    const hit = fitting.find((l) => !used.has(l));
    const label = (charge.kind === 'other' ? 'charge "' + sbText(charge.description).slice(0, 60) + '"' : charge.kind) + ' of ' + (sbMoney(amount, currency) || 'an unknown amount');
    facts.charges.push({ charge, hit });
    if (!hit) { say.Money.push(label + ' is on the bill, not on ' + names); continue; }
    used.add(hit);
    if (sbSame(sbUnits(hit.line), hit.free) || !hit.free) claims.push({ group: 'Money', label, need: xbDec.parse('1'), lines: fitting.map((l) => ({ key: l.key, number: l.doc.number, left: xbDec.parse('1') })) });
  }
  [...receiptLines, ...orderLines].forEach(({ code }) => { if (code) join([code]); });

  const groups = new Map();
  const groupOf = (code) => { const key = root(code); if (!groups.has(key)) groups.set(key, { bill: [], received: [], ordered: [] }); return groups.get(key); };
  const missing = [];
  for (const f of found) if (f.codes.length) groupOf(f.codes[0]).bill.push(f); else missing.push(f);
  facts.missing = missing;
  for (const l of receiptLines) if (!used.has(l) && l.code) groupOf(l.code).received.push(l);
  for (const l of orderLines) if (l.code) groupOf(l.code).ordered.push(l);
  for (const l of receiptLines) {
    const amount = sbNum(l.line.amount);
    if (!l.code && !used.has(l) && amount && !xbDec.isZero(amount)) say.Money.push(l.doc.number + ' has a line without an item for ' + sbMoney(amount, currency));
  }

  for (const f of missing) {
    const amount = sbNum(f.line.amount);
    say.Items.push(lineName(f) + ': ' + sbShow(sbNum(f.line.quantity)) + ' billed, not found in AutoCount' + (index.old ? "'s item list of " + sbWhen(index.asOf) + ', which is old: look it up in AutoCount' : '') + (amount && xbDec.isZero(amount) ? ' (no charge)' : ''));
  }
  const byStyle = [];
  let toCome = 0;
  for (const g of groups.values()) {
    const stillOrdered = sbSum(g.ordered.map(({ line }) => { const a = sbUnits(line); const b = sbSum([sbNum(line.received), sbNum(line.received_free)]); return a && b ? xbDec.sub(a, b) : null; }));
    if (!g.bill.length && !g.received.length) {
      if (!stillOrdered || xbDec.cmp(stillOrdered, xbDec.zero) > 0) toCome += 1;
      continue;
    }
    const label = g.bill.length ? [...new Set(g.bill.map(lineName))].slice(0, 3).join(' / ') + (new Set(g.bill.map(lineName)).size > 3 ? ' and more' : '')
      : g.received[0].code + ' ' + ((index.items.get(g.received[0].code) || {}).description || '').slice(0, 60);
    if (g.bill.some((f) => !f.exact)) byStyle.push(label.trim());
    const received = sbSum(g.received.map((l) => l.left.all));
    const free = sbSum(g.received.map((l) => l.left.free));
    // Of an order only what no other receipt or invoice took: ordered - received so far + what these receipts brought.
    const linked = g.received.filter((l) => (l.line.sources || []).some((s) => s.kind === 'PO'));
    const ordered = g.ordered.length ? sbSum([stillOrdered, ...linked.map((l) => l.left.all)]) : null;

    // The same item on several lines with the same units and other prices is one item in parts (a jacket's shell and
    // lining), or really several. What arrived decides, then what was ordered; when neither says it, what is nearer.
    const clusters = new Map();
    for (const f of g.bill) {
      const key = f.exact ? f.codes[0] : [f.line.barcode, f.line.supplier_item, f.line.colour, f.line.size].map(sbName).join('|');
      clusters.set(key, [...(clusters.get(key) || []), f]);
    }
    const several = [...clusters.values()].filter((c) => c.length > 1).map((c) => {
      const first = sbNum(c[0].line.quantity);
      const prices = new Set(c.map(({ line }) => { const p = sbNum(line.unit_price); return p ? xbDec.text(p) : ''; }));
      const parts = first && c.every(({ line }) => sbSame(sbNum(line.quantity), first) && sbNum(line.amount) && !xbDec.isZero(sbNum(line.amount)))
        && prices.size === c.length && !prices.has('');
      return { lines: c, first, parts };
    });
    const units = (once, list) => sbSum(list.filter((f) => !once || !several.some((c) => c.parts && c.lines.indexOf(f) > 0)).map(({ line }) => sbNum(line.quantity)));
    const full = units(false, g.bill);
    const folded = units(true, g.bill);
    let once = false;
    if (several.some((c) => c.parts) && full) {
      const apart = (d) => xbDec.abs(xbDec.sub(received, d));
      if (g.received.length && sbSame(received, full)) once = false;
      else if (sbSame(ordered, full)) once = false;
      else if (sbSame(ordered, folded) || (g.received.length && sbSame(received, folded))) once = true;
      else once = Boolean(g.received.length && received) && xbDec.cmp(apart(folded), apart(full)) < 0;
    }
    const billed = once ? folded : full;
    if (g.bill.length && g.received.length) {
      // What the bill's own AutoCount invoice took from the receipt is not asked for again.
      const own = sbSum(g.received.map((l) => (l.left.all && l.free ? xbDec.sub(l.left.all, l.free) : null)));
      const need = billed && own ? xbDec.sub(billed, own) : null;
      if (!need || xbDec.cmp(need, xbDec.zero) > 0) claims.push({ group: 'Units', label, need, lines: g.received.map((l) => ({ key: l.key, number: l.doc.number, left: l.free })) });
    }
    const charged = units(once, g.bill.filter(({ line }) => !(sbNum(line.amount) && xbDec.isZero(sbNum(line.amount)))));
    const amount = sbSum(g.bill.map(({ line }) => sbNum(line.amount)));
    for (const c of several) {
      say.Units.push([...new Set(c.lines.map(lineName))].slice(0, 3).join(' / ') + ': billed on ' + c.lines.length + ' lines (' + c.lines.map(({ line }) => sbShow(sbNum(line.quantity)) + ' at ' + (line.unit_price || '?')).join(', ') + '), counted as '
        + sbShow(once && c.parts ? c.first : units(false, c.lines)) + (once && c.parts ? ': the prices are added up, the units count once' : ''));
    }

    if (g.bill.length) facts.groups.push({ label, billed, amount, exact: g.bill.every((f) => f.exact), lines: g.received });
    const uneven = [];
    if (!g.bill.length) {
      if (received && xbDec.isZero(received)) continue;
      uneven.push(sbShow(received) + ' received but not billed');
      if (free && !xbDec.isZero(free) && sbSame(free, received)) uneven.push('free goods');
    } else if (!billed || !received) uneven.push('units are unknown');
    else {
      const apart = xbDec.sub(billed, received);
      if (xbDec.cmp(apart, xbDec.zero) > 0) uneven.push(sbShow(apart) + ' billed but not received');
      if (xbDec.cmp(apart, xbDec.zero) < 0) uneven.push(sbShow(xbDec.neg(apart)) + ' received but not billed' + (sbSame(free, xbDec.neg(apart)) ? ' (free goods)' : ''));
    }
    if (orders.length && g.ordered.length && g.bill.length) {
      if (!ordered) uneven.push('ordered units are unknown');
      else {
        const more = billed ? xbDec.sub(billed, ordered) : null;
        if (more && xbDec.cmp(more, xbDec.zero) > 0) uneven.push(sbShow(more) + ' more than ordered');
        const open = received ? xbDec.sub(ordered, received) : null;
        if (open && xbDec.cmp(open, xbDec.zero) > 0) uneven.push(sbShow(open) + ' ordered but not received yet');
      }
    }
    if (uneven.length) {
      const others = [...new Set(g.received.flatMap((l) => (ac.billedBy.get(ac.lineKey(l.doc.key, l.line.key)) || []).filter((b) => !mine.has(b.invoice)).map((b) => b.invoice.number)))];
      say.Units.push(label + ': billed ' + (g.bill.length ? sbShow(billed) : '0') + ', received ' + sbShow(received) + (g.ordered.length ? ', ordered ' + sbShow(ordered) : '')
        + ': ' + uneven.join(', ') + (others.length ? '; other units are billed on ' + others.join(', ') : ''));
    }
    if (orders.length && !g.ordered.length) say.Items.push(label + ': not on ' + sbList(orders));
    const unit = new Set([...g.received, ...g.ordered].map((l) => sbText(l.line.unit).toUpperCase()).filter(Boolean));
    if (unit.size > 1) say.Units.push(label + ': AutoCount counts in ' + [...unit].join(' and ') + ', so the units may not compare');

    // Prices, after discount, per unit that is charged for.
    if (!g.bill.length) continue;
    const wrong = [];
    for (const [name, lines] of [['receipt', g.received], ['order', g.ordered]]) {
      if (!lines.length) continue;
      const theirs = sbSum(lines.map((l) => amountOf(l.line)));
      const paid = sbSum(lines.map((l) => sbNum(l.line.quantity)));
      // 12 for the price of 10 may be keyed as 12 cheaper ones: the same units for the same money is no difference.
      if (sbSame(theirs, amount) && sbSame(sbSum(lines.map((l) => sbUnits(l.line))), billed)) continue;
      const nothing = (d) => d && xbDec.isZero(d);
      if (!amount || !charged || !theirs || !paid) wrong.push([name, 'unknown']);
      else if (nothing(charged) && nothing(theirs)) continue;
      else if (nothing(charged) || nothing(paid)) wrong.push([name, nothing(paid) ? 'free' : sbEach(theirs, paid, currency)]);
      else if (sbPricesDiffer(amount, charged, theirs, paid, currency)) wrong.push([name, sbEach(theirs, paid, currency)]);
    }
    if (wrong.length) {
      say.Price.push(label + ': billed at ' + (charged && xbDec.isZero(charged) ? 'no charge' : sbEach(amount, charged, currency)) + ' each, ' + wrong.map(([name, price]) => name + ' ' + price).join(', '));
    }
  }

  if (toCome) say.Items.push((toCome === 1 ? '1 item' : toCome + ' items') + ' of ' + sbList(orders) + ' not on this bill and not received yet');

  // Money.
  const docs = [...receipts, ...orders];
  const otherCurrency = docs.filter((d) => sbText(d.currency) !== currency);
  if (!currency) say.Money.push('the bill names no currency');
  else if (otherCurrency.length) say.Money.push('the bill is in ' + currency + ', AutoCount has ' + otherCurrency.map((d) => d.number + ' in ' + (d.currency || 'no currency')).join(', '));
  if (currency && currency !== supplier.currency) say.Money.push('the bill is in ' + currency + ', Stock suppliers says ' + supplier.currency);
  const tax = form.tax_amount ? sbNum(form.tax_amount) : null;
  if (!supplier.tax_expected) {
    const taken = receipts.filter((r) => r.lines.some((l) => (sbNum(l.tax_amount) && !xbDec.isZero(sbNum(l.tax_amount))) || (sbNum(l.amount) && sbNum(l.amount_before_tax) && !sbSame(sbNum(l.amount), sbNum(l.amount_before_tax)))));
    if (taken.length) say.Money.push('AutoCount took GST out of the prices of ' + sbList(taken) + ', but this supplier charges none');
    if (tax && !xbDec.isZero(tax)) say.Money.push('the bill charges tax of ' + sbMoney(tax, currency) + ', but this supplier normally charges none');
  } else if (!tax) say.Money.push('the bill shows no GST');
  else {
    const before = sbSum([bill.goods, bill.freight, bill.others, xbDec.neg(xbDec.abs(sbNum(form.discount_total || '0') || xbDec.zero))]);
    const should = before ? xbDec.mul(before, xbDec.mul(xbDec.parse(gstPercent), xbDec.parse('0.01'))) : null;
    if (!should || !sbTiny(xbDec.sub(should, tax), currency)) say.Money.push('the GST on the bill is ' + sbMoney(tax, currency) + ', ' + gstPercent + '% of the amount before GST is ' + (should ? sbEach(should, xbDec.parse('1'), currency) : 'unknown'));
  }
  const discount = form.discount_total ? sbNum(form.discount_total) : xbDec.zero;
  if (!discount || !xbDec.isZero(discount)) say.Money.push('the bill takes off ' + (sbMoney(discount, currency) || 'an unknown discount') + ' for the whole invoice');
  const whole = receiptLines.every((l) => sbSame(l.left.all, sbUnits(l.line)));
  const theirs = sbSum(receiptLines.map((l) => amountOf(l.line)));
  const ours = sbSum([bill.goods, ...[...used].map((l) => amountOf(l.line)), discount ? xbDec.neg(xbDec.abs(discount)) : null]);
  if (!whole) say.Money.push('part of ' + names + ' is billed on another invoice, so the totals are not compared');
  else if (!theirs || !ours) say.Money.push('the total could not be compared, because an amount is unknown');
  else if (xbDec.cmp(theirs, ours) !== 0) {
    const apart = xbDec.sub(ours, theirs);
    say.Money.push('goods on the bill are ' + sbMoney(ours, currency) + ', on ' + names + ' ' + sbMoney(theirs, currency) + ': ' + sbMoney(xbDec.abs(apart), currency) + (sbTiny(apart, currency) ? ' apart (rounding)' : ' apart'));
  }

  // Trust: how far this comparison can be believed.
  const late = orders.filter((o) => form.invoice_date && o.day > form.invoice_date);
  if (late.length) say.Trust.push(sbList(late) + ' was made after the invoice date, so it may be copied from the bill');
  if (!orders.length) say.Trust.push(names + ' has no purchase order, so nothing was compared with an order');
  if (!form.invoice_date) say.Trust.push('the invoice date is unknown');
  const elsewhere = invoice ? [] : ac.invoices.filter((d) => d.supplier_code !== supplier.creditor_code && sbKey(d.supplier_reference) === sbKey(form.invoice_no)
    && !sbInvoiceProblems(bill, supplier, d, amountOf).some((text) => /^(it is in|its total)/.test(text)));
  if (elsewhere.length) say.Trust.push('the same invoice number and total is keyed under another supplier code: ' + elsewhere.map((d) => d.number + ' (' + d.supplier_code + ')').join(', '));
  say.Trust.push(...sbMatchNotes(form, supplier, ac, receipts, orders, typed), ...sbBilledAlready(form, supplier, ac, receipts, invoice, mine));
  if (byStyle.length) say.Trust.push('compared by style only, not by colour and size: ' + byStyle.slice(0, 20).join('; ') + (byStyle.length > 20 ? ' and ' + (byStyle.length - 20) + ' more' : ''));
  say.Trust.push(...bill.notes);
  return { ...out, status: 'CHECK', reason: '', canApprove: receipts.length > 0 };
}
// Where the invoice keyed in AutoCount does not agree with the bill. Empty = it agrees (a rounding is named apart).
function sbInvoiceProblems(bill, supplier, invoice, amountOf) {
  const { currency } = bill.form;
  const list = [];
  if (sbText(invoice.currency) !== currency) list.push('it is in ' + (invoice.currency || 'no currency') + ', the bill in ' + (currency || 'no currency'));
  const taxes = sbSum(invoice.lines.map((l) => (l.tax_amount === '' ? xbDec.zero : sbNum(l.tax_amount))));
  const lines = sbSum(invoice.lines.filter((l) => sbText(l.item) || sbText(l.amount)).map(amountOf));
  const keyed = supplier.tax_expected ? sbSum([lines, taxes]) : lines;
  if (!supplier.tax_expected && taxes && !xbDec.isZero(taxes)) list.push('AutoCount took GST out of it, but this supplier charges none');
  if (!keyed || !bill.total) list.push('its total could not be compared');
  else if (!sbTiny(xbDec.sub(keyed, bill.total), currency)) list.push('its total is ' + sbMoney(keyed, currency) + ', the bill says ' + sbMoney(bill.total, currency));
  if (!invoice.lines.some((l) => (l.sources || []).some((s) => s.kind === 'GR'))) list.push('it was not made from a goods receipt');
  return list;
}

// A bill that is ticked and in AutoCount, while the rest of its receipt is keyed for other bills afterwards: what the check
// said before each of those invoices, newest first. A tick for one of these still counts (see sbRowCells). Never when a later
// invoice bills units or freight that this bill asks for and its own invoice did not take.
function sbBefore(r, compare, ac) {
  if (!r.invoice || r.status !== 'CHECK') return [];
  const lines = r.receipts.flatMap((doc) => doc.lines.map((line) => ac.lineKey(doc.key, line.key)));
  const others = [...new Set(lines.flatMap((key) => (ac.billedBy.get(key) || []).map((b) => b.invoice)))].filter((invoice) => invoice !== r.invoice);
  // AutoCount counts its document keys up.
  if (!others.every((invoice) => /^\d{1,18}$/.test(String(invoice.key)))) return [];
  others.sort((a, b) => (BigInt(a.key) > BigInt(b.key) ? -1 : 1));
  return others.slice(0, 10).map((_, i) => new Set(others.slice(0, i + 1))).map((later) => ({ later, was: compare(later) }))
    .filter(({ later, was }) => !was.claims.some((claim) => claim.lines.some((l) => (ac.billedBy.get(l.key) || []).some((b) => later.has(b.invoice)))))
    .map(({ was }) => was);
}

// Open bills that together take more of a receipt than it has. `list` is every compared row as { number, supplier, r }, `blocked`
// every row that could not be compared this time as { number, supplier, receipts }. Says it in each row that is part of it.
// Bills that share receipts only in part are looked at in every combination of the receipt lines they can use.
function sbShared(list, blocked) {
  const found = new Map(list.map((row) => [row, new Set()]));
  const tell = (row, group, text) => found.get(row).add(group + '|' + text);
  const bills = new Map();
  for (const row of list) {
    row.bill = row.supplier + '|' + sbKey(row.number);
    bills.set(row.bill, [...(bills.get(row.bill) || []), row]);
    for (const other of blocked) {
      const both = row.r.receipts.map((d) => d.number).filter((number) => other.receipts.includes(number));
      if (other.supplier === row.supplier && both.length) tell(row, 'Trust', other.number + ' also uses ' + both.join(', ') + ' and could not be compared this time');
    }
  }
  for (const rows of bills.values()) if (rows.length > 1) for (const row of rows) tell(row, 'Trust', 'this invoice stands in ' + rows.length + ' rows of this tab: keep one and set the other aside');

  // Claims that share a receipt line, directly or through another bill, belong together.
  const claims = list.flatMap((row) => row.r.claims.map((claim) => ({ ...claim, row, keys: claim.lines.map((l) => claim.group + '|' + row.supplier + '|' + l.key) })));
  const byKey = new Map();
  for (const claim of claims) for (const key of claim.keys) byKey.set(key, [...(byKey.get(key) || []), claim]);
  const done = new Set();
  for (const first of claims) {
    if (done.has(first)) continue;
    done.add(first);
    const near = [first];
    for (const claim of near) for (const key of claim.keys) for (const next of byKey.get(key)) if (!done.has(next)) { done.add(next); near.push(next); }
    if (new Set(near.map((c) => c.row.bill)).size < 2) continue;
    const lines = new Map(near.flatMap((c) => c.lines.map((l, i) => [c.keys[i], l])));
    const sets = new Map(near.map((c) => [[...c.keys].sort().join(), new Set(c.keys)]));
    const single = sets.size;
    for (const a of sets.values()) {
      for (const b of [...sets.values()]) {
        const all = new Set([...a, ...b]);
        if (sets.size < 300 && all.size < a.size + b.size) sets.set([...all].sort().join(), all);
      }
    }
    sets.set([...lines.keys()].sort().join(), new Set(lines.keys()));
    [...sets.values()].forEach((set, at) => {
      const inside = near.filter((c) => c.keys.every((key) => set.has(key)));
      const together = [...new Map(inside.map((c) => [c.row.bill, sbText(c.row.number)])).entries()].sort((a, b) => (a[1] < b[1] ? -1 : 1));
      if (together.length < 2) return;
      // One invoice in two rows is one bill: the row that takes more counts.
      const needs = together.map(([bill]) => bills.get(bill).map((row) => sbSum(inside.filter((c) => c.row === row).map((c) => c.need)))
        .reduce((most, d) => (!most || !d ? null : xbDec.cmp(d, most) > 0 ? d : most)));
      const need = sbSum(needs);
      const own = [...set].map((key) => lines.get(key));
      const left = sbSum(own.map((l) => l.left));
      if (need && left ? xbDec.cmp(need, left) <= 0 : at >= single) return;
      const receipts = [...new Set(own.map((l) => l.number))].sort().join(', ');
      const names = 'the open bills ' + together.map(([, number]) => number).join(', ');
      const what = first.group === 'Money' ? ' all bill the same ' + (own.length > 1 ? own.length + ' lines' : 'line') + ' of ' + receipts
        : need && left ? ' together bill ' + sbShow(need) + ', ' + receipts + (receipts.includes(',') ? ' have ' : ' has ') + sbShow(left) + ' left'
          : ' all bill from ' + receipts + ', and not all units are known';
      for (const c of inside) tell(c.row, c.group, c.label + ': ' + names + what);
    });
  }
  // In a fixed order, so sorting the Sheet never changes a check_id.
  for (const [row, texts] of found) row.r.shared = texts.size > 0;
  for (const [row, texts] of found) for (const t of [...texts].sort()) for (const { say } of [row.r, ...row.r.before]) say[t.slice(0, t.indexOf('|'))].push(t.slice(t.indexOf('|') + 1));
}

// One row against AutoCount, on its own. The second one is what sbRowCopies returns. `r` is null when it cannot be compared.
function sbCompareRow(cells, { copies, all, gone }, suppliers, ac, index, gstPercent) {
  const bill = sbBill(copies);
  if (gone) bill.notes.unshift('no readable file of this bill is in Google Drive any more, so an old reading was compared');
  const head = sbHead(bill, suppliers);
  if (!head.cells.invoice_no && cells.invoice_no) {
    // A file without a number says nothing about whose bill it is: the row keeps the number it has. The supplier is looked up
    // by every file the row ever had, because it may have been renamed or typed over. It stays when no file says it.
    Object.assign(head.cells, { supplier: sbRowSupplier(all, sbKey(cells.invoice_no), suppliers) || cells.supplier, invoice_no: cells.invoice_no });
  }
  if (head.state) return { head, r: null, beside: bill.beside };
  const otherName = sbNameNote(bill.form.supplier_name, head.supplier);
  if (otherName) bill.notes.unshift(otherName);
  const compare = (later) => sbCompare(bill, head.supplier, ac, index, cells.use_receipts, gstPercent, later);
  const r = compare();
  return { head, bill, r: { ...r, before: cells.approve === true ? sbBefore(r, compare, ac) : [] } };
}
// The cells of one row. `cells` is the row as it stands in the Sheet. Returns only cells that the workflow owns.
// A tick counts only when it carries the check_id of this very result.
// What the other files of the bill say is told from the first hour, also when the bill itself cannot be compared yet.
const sbSayBeside = (beside) => (beside.length ? { differences: beside.map((text) => '- Trust: ' + text).join('\n'), difference_count: beside.length } : {});
function sbRowCells(cells, { head, r, beside }, checkedAt) {
  const out = { ...head.cells, orders: '', receipts: '', result: head.reason, differences: '', difference_count: 0, checked_at: checkedAt, check_id: '', status: head.state, ac2_invoice: '', note: '' };
  if (!r) return { ...out, ...sbSayBeside(beside), note: cells.approve === true ? 'The tick is not used: there is nothing to approve yet.' : '' };

  const agrees = Boolean(r.invoice) && !r.invoiceProblems.length;
  const differences = Object.entries(r.say).flatMap(([group, list]) => list.map((text) => group + ': ' + text));
  if (r.invoice && !agrees) differences.push('Trust: already keyed as ' + r.invoice.number + ', but ' + r.invoiceProblems.join('; '));
  out.orders = sbList(r.orders);
  out.receipts = sbList(r.receipts);
  out.ac2_invoice = r.invoice ? r.invoice.number : '';
  out.difference_count = differences.length;
  out.differences = differences.map((d) => '- ' + d).join('\n');
  // A Sheet cell takes 50,000 characters. A list that does not fit was never seen in full, so it cannot be approved.
  const tooLong = out.differences.length > 45000;
  if (tooLong) out.differences = out.differences.slice(0, 44000) + '\n(the list is longer than a cell can hold: compare this bill by hand)';
  const canApprove = r.canApprove && !tooLong;
  if (canApprove) {
    out.check_id = 'c-' + apSha256Text(JSON.stringify([...SB_HEAD.map((name) => out[name]), out.orders, out.receipts, differences])).slice(0, 16);
  }
  const approved = canApprove && cells.approve === true && sbText(cells.approved_check) === out.check_id;
  const count = differences.length === 1 ? '1 difference' : differences.length + ' differences';
  const already = r.invoice ? 'Already keyed in AutoCount as ' + r.invoice.number + '. ' : '';
  if (r.status !== 'CHECK') {
    // The invoice may agree although nobody can say which receipt it belongs to.
    out.status = r.status;
    out.result = already + r.reason;
  } else if (agrees && (approved || !differences.length)) {
    out.status = 'IN AUTOCOUNT';
    out.result = 'In AutoCount: ' + r.invoice.number + (approved && differences.length ? ', approved with ' + count : '');
  } else {
    out.status = approved ? 'APPROVED' : 'CHECK';
    out.result = already + (differences.length ? count : 'The bill agrees with ' + out.receipts);
  }
  if (cells.approve === true && !approved && out.status !== 'IN AUTOCOUNT') {
    // Only other bills of the same receipt were keyed since the tick: this one is finished, and stays as it was approved.
    const was = (r.before || []).map((earlier) => sbRowCells(cells, { head, r: earlier }, checkedAt)).find((row) => row.status === 'IN AUTOCOUNT' && row.check_id === sbText(cells.approved_check));
    if (was) return was;
    if (!canApprove) out.note = 'The tick is not used: there is nothing to approve yet.';
    else if (!sbText(cells.approved_check)) out.note = 'The tick is not used: it does not say which check was seen.';
    else out.note = 'The check changed after the tick. Look at it again and tick once more.';
  }
  return out;
}
// A file nobody could read, without a number, that was deleted or replaced: the row asks for nothing any more.
function sbFileGone(cells) {
  const files = sbReadFiles(cells.read_files);
  return !sbKey(cells.invoice_no) && !sbText(cells.document) && SB_UNREAD.includes(cells.status) && sbMadeForFile(cells) && files.every((f) => f.day === 'gone');
}
const SB_MINUTES_AHEAD = 10;
const SB_ITEM_LIST_HOURS = 48;
// 20 Dec 2026 07:30, Singapore time.
function sbWhen(ms) {
  const day = new Date(ms + 8 * 3600000).toISOString();
  const month = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][Number(day.slice(5, 7)) - 1];
  return Number(day.slice(8, 10)) + ' ' + month + ' ' + day.slice(0, 4) + ' ' + day.slice(11, 16);
}
// Which copies belong to a row? `invoice_no` and `document` may have been typed over, so its files and its row_id are asked too.
// Returns { mine, changed }: `mine` tells of each copy whether it shows this bill, or shows no number and may be it.
function sbRowBill(cells, all) {
  const number = sbKey(cells.invoice_no);
  const shows = ({ form }) => Boolean(number) && sbKey(form.invoice_no) === number;
  const read = all.filter(({ form }) => form.outcome === 'read');
  const unread = all.filter(({ form }) => form.outcome !== 'read');
  // Nobody could read a part of the file, and it shows no number. The row may be the one of that part.
  const hasPart = ({ md5 }) => unread.some((c) => c.md5 === md5 && !sbKey(c.form.invoice_no));
  let kind = sbText(cells.document) || (sbIsCredit(cells) ? 'credit note' : '');
  // Emptied by hand, or a row nobody could read. It is about the readable invoice of its files, when that has the number of the
  // row or nothing else in the file can be meant.
  if (!kind && read.some((c) => sbDocument(c.form) === 'invoice' && (shows(c) || !hasPart(c)))) kind = 'invoice';
  const readable = (c) => c.form.outcome === 'read' && shows(c) && sbDocument(c.form) === kind;
  // Only a file nobody could read shows this number: the row is about that one.
  if (kind === 'invoice' && !all.some(readable) && unread.some(shows)) kind = '';
  const mine = (c) => (c.form.outcome === 'read' ? readable(c) : !sbKey(c.form.invoice_no) || !number || shows(c));
  // Was the row made for another bill that one of its files shows?
  const other = all.some(({ md5, form }) => {
    const theirs = sbKey(form.invoice_no);
    const credit = sbDocument(form) === 'credit note';
    return Boolean(theirs) && (theirs !== number || credit !== (kind === 'credit note'))
      && [sbBillId(cells.supplier, theirs, credit), sbBillId(form.supplier_name, theirs, credit), sbFileId(md5, theirs, credit)].includes(sbText(cells.row_id));
  });
  // A number that a person typed into the row of a scan is kept, as long as no file of the row shows any.
  const lost = kind ? !all.some(readable) : number ? unread.some((c) => sbKey(c.form.invoice_no)) && !unread.some(shows) : !sbMadeForFile(cells);
  return { mine, changed: other || lost };
}
// The copies of one row that count. A version that is gone from Drive counts only while no readable one is there.
// Returns { copies, all, gone, files }, or why there are none: { missing } or { changed }. `all` are the row's copies with the
// ones that are gone, `files` its files without those that show nothing of this bill: they came while its number was another one.
function sbRowCopies(files, readings, cells) {
  const read = (list) => list.map((f) => { const r = readings.get(f.md5); return r && { ...r, file_id: f.file_id || r.file_id, file_name: f.file_name || r.file_name }; });
  const forms = (list) => list.filter(Boolean).flatMap((r) => r.forms.map((form) => ({ md5: r.md5, file_id: r.file_id, file_name: r.file_name, folders: r.folders, form })));
  const live = read(files.filter((f) => f.day !== 'gone'));
  const old = read(files.filter((f) => f.day === 'gone'));
  if (!files.length || live.some((r) => !r)) return { missing: true };
  const { mine, changed } = sbRowBill(cells, forms([...live, ...old]));
  const readable = ({ form }) => form.outcome === 'read';
  const now = forms(live).filter(mine);
  const before = forms(old).filter(mine);
  if (![...now, ...before].some(readable) && old.some((r) => !r)) return { missing: true };
  const all = [...now, ...before];
  if (changed || !all.length) return { changed: true };
  const kept = files.filter((f) => !readings.has(f.md5) || all.some((c) => c.md5 === f.md5));
  if (now.some(readable)) return { copies: now, all, files: kept };
  if (before.some(readable)) return { copies: [...before.filter(readable), ...now], all, files: kept, gone: true };
  return { copies: now.length ? now : before, all, files: kept };
}
// Nobody compares a row again that was set aside or is in AutoCount.
const sbIsDone = (cells) => cells.set_aside === true || cells.status === 'IN AUTOCOUNT';
// Which saved readings does the check open? Those of the rows it looks at, and those of a closed row that may be about the same
// number as one of them, and does not say by its row_id which supplier of the table it belongs to (see sbOtherRows).
function sbToOpen(rows, suppliers, nowMs) {
  const names = new Set(suppliers.map((s) => s.supplier));
  const plain = (mark) => mark.replace(/^[-~]+/, '');
  const list = rows.filter(({ cells }) => sbText(cells.row_id)).map(({ cells }) => ({ cells, files: sbReadFiles(cells.read_files), open: !sbIsClosed(cells, nowMs) }));
  const numbersOf = ({ cells, files }) => [sbKey(cells.invoice_no), ...files.flatMap((f) => f.bills.map(plain))].filter(Boolean);
  const open = list.filter((row) => row.open);
  const asked = new Set(open.flatMap(numbersOf));
  const byName = ({ cells, files }) => !cells.document && !sbKey(cells.invoice_no) && open.some((o) => files.some((f) => sbNameHas(f.file_name, o.cells.invoice_no)));
  const unsure = list.filter((row) => !row.open && (numbersOf(row).some((n) => asked.has(n)) || byName(row)) && !names.has(sbAbout(row.cells, names).supplier));
  // The open rows come last, because the last reading of a file counts.
  const files = new Map([...unsure.flatMap((row) => row.files).slice(-SB_LOOK_BACK), ...open.flatMap((row) => row.files)].map((f) => [f.md5 + f.reading_id, f]));
  return { open: open.length, files: [...files.values()] };
}
// Such a row is not looked at again, so another row with that number says that it is there, and what it shows: the two may be one
// bill. Returns what to say about the row of the bill `head`. A number, a supplier or a document that was typed over there hides
// nothing: its row_id and its files are asked too (see sbAbout), and a row is left out only when it is known to be another
// supplier's, by its row_id or by its saved readings. When none could be opened, or nobody knows the supplier of `head`, it is named.
function sbOtherRows(rows, suppliers, readings) {
  const names = new Set(suppliers.map((s) => s.supplier));
  const done = rows.filter(({ cells }) => sbIsDone(cells)).map(({ cells }) => {
    const files = sbReadFiles(cells.read_files);
    return { cells, files, theirs: sbKey(cells.invoice_no), bills: files.flatMap((f) => f.bills).map((mark) => mark.replace(/^~/, '')) };
  }).sort((a, b) => (sbText(a.cells.row_id) < sbText(b.cells.row_id) ? -1 : 1));
  // Working out an id takes time, so this is asked only of a row that has something to do with the number.
  const aboutOf = (row) => {
    if (!row.about) {
      const about = sbAbout(row.cells, names);
      const copies = names.has(about.supplier) ? [] : row.files.map((f) => readings.get(f.md5)).filter(Boolean).flatMap((r) => r.forms.map((form) => ({ ...r, form })));
      row.about = { ...about, supplier: names.has(about.supplier) ? about.supplier : sbRowSupplier(copies, (about.bills[0] || '').replace(/^-/, ''), suppliers), copies };
    }
    return row.about;
  };
  // Was the number typed over with that of another bill in the same file? Then the date and the amounts are still those of the bill
  // the row is about. When no reading of that bill could be opened, only another row can show it (see sbIsDoubled).
  const isStill = ({ cells, about }, bill) => {
    const own = about.copies.filter((copy) => sbBillMark(copy.form) === bill);
    return own.length ? own.some((copy) => sbSameHead(cells, sbBill([copy]).cells)) : sbIsDoubled(cells, rows, names);
  };
  return (own, head) => {
    const number = sbKey(head.invoice_no);
    const credit = sbIsCredit(head);
    if (!number) return '';
    const bill = (credit ? '-' : '') + number;
    const may = (row) => {
      const { cells, files, theirs, bills } = row;
      const shows = theirs === number && sbIsCredit(cells) === credit;
      const byName = !credit && !cells.document && !theirs && files.some((f) => sbNameHas(f.file_name, head.invoice_no));
      if (!shows && !byName && !bills.includes(bill)) return false;
      const { supplier, bills: about } = aboutOf(row);
      if (!shows && !byName && !about.includes(bill) && !(bills.includes(bill) && isStill(row, bill))) return false;
      return !supplier || !names.has(head.supplier) || supplier === head.supplier || (shows && cells.supplier === head.supplier);
    };
    return done.filter((row) => row.cells !== own && may(row)).map(({ cells }) => {
      const its = sbText(cells.invoice_no);
      const shown = [its === sbText(head.invoice_no) ? '' : 'it shows ' + (its || 'no number'), cells.supplier === head.supplier ? '' : sbText(cells.supplier), sbText(cells.invoice_date), cells.document ? [cells.currency, cells.total || cells.goods].map(sbText).filter(Boolean).join(' ') : 'nobody could read it'];
      return 'Another row with this number ' + (cells.set_aside === true ? 'was set aside' : 'is in AutoCount as ' + sbText(cells.ac2_invoice)) + ' (' + shown.filter(Boolean).join(', ') + ').';
    }).join(' ');
  };
}
// Every open row against files that are fresh enough. Returns { rows: [{ row_id, seen, cells }], problems }, only cells that
// differ from the Sheet. `seen` is what people had filled in: a row changed since then waits for the next hour.
// AutoCount's file older than 3 hours: nothing is compared and no tick is accepted, the rows only say from when the data is.
// `planOf` (sbPosting) is given only when approved bills are handed to the poster. Then `posting` says of every row that was looked
// at: { row_id, seen, known, status, check_id, plan }. `known` false = this run could not compare it.
function sbCheckAll(rows, readings, suppliers, purchaseFile, itemFile, gstPercent, nowMs, planOf = null) {
  const problems = [];
  const asAt = Date.parse(purchaseFile && purchaseFile.as_at_local);
  const ac = sbAutoCount(purchaseFile);
  const index = sbItems(itemFile, ac);
  const hours = (nowMs - asAt) / 3600000;
  // A clock may be some minutes ahead. A later date is a wrong one, and would look fresh for ever.
  if (Math.min(hours, (nowMs - index.asOf) / 3600000) * 60 < -SB_MINUTES_AHEAD) throw new Error('SB_AC_FILE: dated in the future');
  index.old = (nowMs - index.asOf) / 3600000 >= SB_ITEM_LIST_HOURS;
  const stale = hours >= 3;
  if (stale && sbTellNow(hours, 3, nowMs)) problems.push('SB_AC_FILE_OLD');
  const from = 'AutoCount data from ' + sbWhen(asAt) + ', not compared since';
  const { byId, twice } = sbRowsById(rows);
  if (twice.length) problems.push('SB_ROW_ID_TWICE');
  const others = sbOtherRows(rows, suppliers, readings);
  const work = [];
  for (const [id, { cells }] of byId) {
    if (sbIsClosed(cells, nowMs)) continue;
    const files = sbReadFiles(cells.read_files);
    const own = sbRowCopies(files, readings, cells);
    const row = { id, cells };
    if (cells.set_aside === true) row.wanted = { status: 'SET ASIDE', result: 'Set aside by a person', check_id: '', note: '' };
    else if (sbFileGone(cells)) {
      row.wanted = { status: 'FILE GONE', result: 'The file nobody could read was deleted or replaced in Google Drive. There is nothing to do here.', check_id: '', note: '' };
    } else if (own.missing) {
      problems.push('SB_READING_MISSING');
      row.wanted = { note: 'A saved reading of this bill is missing, so it was not compared.' };
      row.head = cells;
      row.blocked = true;
    } else if (own.changed) {
      problems.push('SB_ROW_CHANGED');
      row.wanted = { note: 'The invoice number or document of this row was changed by hand and does not fit its files. Restore it.' };
      row.blocked = true;
    } else if (stale) {
      row.wanted = { note: from, ...(cells.checked_at ? {} : sbSayBeside(sbBill(own.copies).beside)) };
      row.head = cells;
    } else {
      row.checked = sbCompareRow(cells, own, suppliers, ac, index, gstPercent);
      row.head = row.checked.head.cells;
      // A file that is let go stands in no row any more, so Stock Bills - Find New Invoices puts it where it belongs.
      if (own.files.length < files.length) row.checked.head.cells.read_files = sbReadFilesText(own.files);
    }
    work.push(row);
  }
  const unsure = [...work.filter((row) => row.blocked), ...rows.filter(({ cells }) => twice.includes(sbText(cells.row_id)) && cells.set_aside !== true)];
  sbShared(work.filter((row) => row.checked && row.checked.r && row.checked.r.status === 'CHECK').map(({ checked }) => ({ number: checked.head.cells.invoice_no, supplier: checked.head.supplier.supplier, r: checked.r })),
    unsure.map(({ cells }) => ({ number: sbText(cells.invoice_no), supplier: sbText(cells.supplier), receipts: sbText(cells.receipts).split(/[\s,]+/).filter(Boolean) })));
  const checkedAt = apNowSgt(nowMs).slice(0, 16).replace('T', ' ');
  const out = [];
  const posting = [];
  for (const { id, cells, head, checked, wanted = sbRowCells(cells, checked, checkedAt) } of work) {
    const seen = Object.fromEntries(SB_PEOPLE.map((name) => [name, cells[name]]));
    const said = head ? others(cells, head) : '';
    if (said) wanted.note = [wanted.note, said, (wanted.status || cells.status) === 'IN AUTOCOUNT' ? '' : 'Look at it before this one is approved or keyed.'].filter(Boolean).join(' ');
    const changed = Object.fromEntries(Object.entries(wanted).filter(([name, value]) => String(cells[name]) !== String(value)));
    if (Object.keys(changed).length) out.push({ row_id: id, seen, cells: changed });
    if (planOf) {
      const r = checked && checked.r;
      posting.push({ row_id: id, seen, known: Boolean(checked || wanted.status), status: wanted.status || cells.status, check_id: wanted.check_id || '',
        plan: r && r.status === 'CHECK' ? planOf(checked.bill, checked.head.supplier, r, gstPercent) : null });
    }
  }
  return { rows: out, problems: [...new Set(problems)], ...(planOf ? { posting } : {}) };
}
// A row that needs no check any more: finished (and marked so), or its unreadable file is gone. Never while the poster may still
// act on it, or a person asks for an undo.
function sbIsClosed(cells, nowMs) {
  if ((cells.undo === true && cells.posting !== 'CANCELLED') || (SB_POSTING_OPEN.includes(cells.posting) && !(cells.status === 'IN AUTOCOUNT' && cells.posting === 'DRY RUN'))) return false;
  if (cells.set_aside === true) return cells.status === 'SET ASIDE';
  if (sbFileGone(cells)) return cells.status === 'FILE GONE';
  return sbIsFinished(cells, nowMs);
}
// ==== END xb_stock_bills.js block "compare" ====

// ==== BEGIN xb_stock_bills.js block "plan" (generated: edit n8n-workflows/shared/xb_stock_bills.js, then run n8n-workflows/scripts/generate_stock_bills_code.py) ====
// What the AutoCount poster takes (parse_stock_approved and StockSource in autocount-ap-poster/xb_ap_poster.py).
const SB_POST_LINES = 400;
const SB_POST_CHARGES = 20;
const SB_POST_NUMBER = 30;
const SB_POST_TAX_CODE = 'TX';
const SB_POST_DOC_RE = /^[\x21-\x7e]{1,30}$/;
const SB_POST_ITEM_RE = /^[\x21-\x7e](?:[\x20-\x7e]{0,28}[\x21-\x7e])?$/;
const SB_POST_CODE_RE = /^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,29}$/;
const SB_POST_KEY_RE = /^[1-9]\d{0,14}$/;
const SB_POST_MONEY_RE = /^\d{1,9}\.\d{2}$/;
const sbFits = (d, places) => Boolean(d) && xbDec.trim(d).s <= places;
// To the cent, half up, as the poster rounds each line.
function sbCents(d) {
  if (d.s <= 2) return d;
  const p = 10n ** BigInt(d.s - 2);
  const u = ((d.u < 0n ? -d.u : d.u) + p / 2n) / p;
  return xbDec.make(d.u < 0n ? -u : u, 2);
}
// The poster knows a supplier by its creditor code in small letters: 400-A001 is 400-a001 in its settings.
const sbPosterKey = (creditorCode) => creditorCode.toLowerCase().replace(/[^a-z0-9_-]/g, '-');

// The receipt lines that one group of bill lines takes: { take: [{ doc, line, quantity }] }, or { hand } or { wait } with the reason.
function sbTake({ label, billed, amount, exact, lines }, currency) {
  if (!billed || !amount || xbDec.cmp(billed, xbDec.zero) <= 0) return { hand: label + ': its units or its amount are not certain' };
  if (!lines.length) return { wait: label + ': billed, but not on the receipt' };
  const left = sbSum(lines.map((l) => l.free));
  if (!left) return { hand: label + ': the units on the receipt are not known' };
  if (xbDec.cmp(billed, left) > 0) {
    const all = sbSum(lines.map((l) => sbUnits(l.line)));
    return all && xbDec.cmp(billed, all) <= 0 ? { hand: label + ': another invoice in AutoCount already bills these goods' } : { wait: label + ': more is billed than was received' };
  }
  const open = lines.filter((l) => !xbDec.isZero(l.free));
  const part = xbDec.cmp(billed, left) < 0;
  if (part && !(exact && open.length === 1)) return { hand: label + ': only a part of what was received is billed, and it is not certain which line' };
  if (open.some((l) => xbDec.cmp(l.free, xbDec.zero) < 0)) return { hand: label + ': AutoCount has billed more than was received' };
  const take = open.map((l) => ({ doc: l.doc, line: l.line, quantity: part ? billed : l.free }));
  const theirs = sbSum(take.map(({ line, quantity }) => { const price = sbNum(line.unit_price); return price ? xbDec.mul(price, quantity) : null; }));
  if (!theirs || sbPricesDiffer(amount, billed, theirs, billed, currency)) return { hand: label + ': the price is not the one on the receipt' };
  return { take };
}

// The posting plan of one compared bill: { payload } for the approved file (v3), or { stop, why }. BY HAND = staff key it. WAITS = a
// person puts something right in AutoCount first. Nothing is guessed: the
// poster gets the very receipt lines, and they must give the bill's own totals.
function sbPosting(bill, supplier, r, gstPercent) {
  const { form } = bill;
  const { currency } = form;
  const hand = [];
  const wait = [];
  if (r.invoice) hand.push('AutoCount already has this invoice as ' + r.invoice.number);
  if (r.shared) wait.push('another open row bills the same receipt (see the differences): settle that one first');
  if (form.invoice_no.length > SB_POST_NUMBER) hand.push('its invoice number has ' + form.invoice_no.length + ' characters, and AutoCount takes ' + SB_POST_NUMBER);
  if (!sbKey(form.invoice_no) || !/^[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?$/.test(form.invoice_no)) hand.push('its invoice number holds signs that cannot be sent');
  if (!/^\d{4}-\d\d-\d\d$/.test(form.invoice_date) || !/^[A-Z]{3}$/.test(currency)) hand.push('its date or its currency is not known');
  if (!SB_POST_CODE_RE.test(supplier.creditor_code)) hand.push('the creditor code in Stock suppliers holds signs that cannot be sent');
  if (form.discount_total && !(sbNum(form.discount_total) && xbDec.isZero(sbNum(form.discount_total)))) hand.push('it takes a discount off the whole bill');
  const lost = r.facts.missing.filter(({ line }) => !(sbNum(line.amount) && xbDec.isZero(sbNum(line.amount)))).length;
  if (lost) hand.push((lost === 1 ? '1 line of the bill is' : lost + ' lines of the bill are') + ' not found in AutoCount');

  const take = [];
  for (const group of r.facts.groups) {
    const found = sbTake(group, currency);
    if (found.hand) hand.push(found.hand); else if (found.wait) wait.push(found.wait); else take.push(...found.take);
  }
  // A freight or charge line that stands on the receipt is billed from there, like the goods. Any other one becomes a line of its own.
  const onReceipt = r.facts.charges.filter(({ hit }) => hit);
  take.push(...onReceipt.map(({ hit }) => ({ doc: hit.doc, line: hit.line, quantity: sbNum(hit.line.quantity) })));
  const charges = r.facts.charges.filter(({ hit }) => !hit).map(({ charge }) => ({ kind: charge.kind === 'freight' ? 'freight' : 'other', amount: sbNum(charge.amount) }));
  if (charges.some(({ amount }) => !amount || xbDec.cmp(amount, xbDec.zero) < 0)) hand.push('the amount of a charge is not certain');
  if (charges.length > SB_POST_CHARGES || take.length > SB_POST_LINES) hand.push('it has too many lines');
  if (!take.length && !hand.length && !wait.length) hand.push('no line of it stands on a receipt');

  // What the receipts must be like.
  const docs = [...new Set(take.map(({ doc }) => doc))];
  const rates = docs.map((doc) => sbNum(doc.rate));
  const one = xbDec.parse('1');
  if (docs.some((doc) => sbText(doc.currency) !== currency)) hand.push('the receipt is in another currency');
  else if (rates.some((rate) => !rate || xbDec.cmp(rate, xbDec.zero) <= 0 || sbSame(rate, one) !== (currency === 'SGD'))) hand.push('the exchange rate on the receipt cannot be right');
  else if (rates.some((rate) => !sbSame(rate, rates[0]))) hand.push('its receipts have different exchange rates');
  const nonZero = (value) => { const d = sbNum(value); return Boolean(d) && !xbDec.isZero(d); };
  if (take.some(({ line }) => nonZero(line.free_quantity) || nonZero(line.discount))) hand.push('the receipt has free units or a discount on a line');
  if (take.some(({ doc, line, quantity }) => !SB_POST_DOC_RE.test(doc.number) || !SB_POST_KEY_RE.test(doc.key) || !SB_POST_KEY_RE.test(line.key)
    || !SB_POST_ITEM_RE.test(line.item) || !SB_POST_CODE_RE.test(line.unit) || !sbFits(quantity, 4) || xbDec.cmp(quantity, xbDec.zero) <= 0 || !sbFits(sbNum(line.unit_price), 6))) {
    hand.push('a line of the receipt holds something that cannot be sent (its number, item, unit, quantity or price)');
  }
  const exact = r.facts.groups.every((group) => group.exact);
  const billed = new Map(take.map(({ line, quantity }) => [line, quantity]));
  if (!exact && r.receipts.some((doc) => doc.lines.some((line) => !sbSame(billed.get(line) || xbDec.zero, sbNum(line.quantity) || xbDec.zero)))) {
    hand.push('it was compared by style only and does not bill the whole receipt');
  }

  // Money. The bill's own figures first, then the receipt lines against them.
  const tax = form.tax_amount ? sbNum(form.tax_amount) : xbDec.zero;
  const total = sbNum(form.total);
  const own = sbSum([bill.goods, bill.freight, bill.others]);
  const near = (a, b) => sbTiny(xbDec.sub(a, b), currency);
  let treatment = 'none';
  if (!total) hand.push('it shows no total');
  else if (!own || !tax) hand.push('an amount on it is not certain');
  else if (!supplier.tax_expected) {
    if (!xbDec.isZero(tax)) hand.push('it charges GST, but this supplier charges none');
    else if (!near(own, total)) hand.push('its own amounts do not add up to its total');
  } else if (xbDec.cmp(tax, xbDec.zero) <= 0) hand.push('it shows no GST');
  else {
    treatment = near(xbDec.add(own, tax), total) ? 'added' : 'included';
    const percent = xbDec.parse(gstPercent);
    const hundred = treatment === 'added' ? xbDec.parse('100') : xbDec.add(xbDec.parse('100'), percent);
    const apart = xbDec.abs(xbDec.sub(xbDec.mul(tax, hundred), xbDec.mul(own, percent)));
    if (treatment === 'included' && !near(own, total)) hand.push('its own amounts do not add up to its total');
    else if (xbDec.cmp(apart, xbDec.mul(xbDec.parse(sbPlaces(currency) ? '0.05' : '5'), hundred)) > 0) hand.push('its GST is not ' + gstPercent + '%');
  }
  const wrongGst = docs.filter((doc) => (treatment !== 'none' && doc.tax_inclusive !== (treatment === 'included'))
    || take.some(({ doc: of, line }) => of === doc && (treatment === 'none'
      ? sbText(line.tax_code) || nonZero(line.tax_amount) || !sbSame(sbNum(line.amount), sbNum(line.amount_before_tax)) : sbText(line.tax_code).toUpperCase() !== SB_POST_TAX_CODE)));
  if (wrongGst.length) wait.push('the GST on ' + sbList(wrongGst) + ' is not right for this supplier: a person corrects the receipt in AutoCount');
  if (!hand.length && !wait.length) {
    const goods = sbSum(take.map(({ line, quantity }) => sbCents(xbDec.mul(sbNum(line.unit_price), quantity))));
    const extra = sbSum(charges.map(({ amount }) => amount));
    const billGoods = xbDec.sub(own, extra);
    const amounts = { goods_total: billGoods, charges_total: extra, tax_total: tax, total };
    if (!near(goods, billGoods) || !near(sbSum([goods, extra, treatment === 'added' ? tax : xbDec.zero]), total)) hand.push('the goods on the receipt do not give the total of the bill');
    else if (![...Object.values(amounts), ...charges.map(({ amount }) => amount)].every((d) => SB_POST_MONEY_RE.test(xbDec.text(d, 2))) || xbDec.isZero(billGoods)) hand.push('an amount on it cannot be sent');
    else {
      const text = (d) => xbDec.text(d, 2);
      return { payload: {
        supplier: sbPosterKey(supplier.creditor_code), creditor_code: supplier.creditor_code, invoice_no: form.invoice_no, invoice_date: form.invoice_date, currency,
        tax_treatment: treatment, item_match: exact ? 'exact' : 'style',
        lines: take.map(({ doc, line, quantity }) => ({ receipt_no: doc.number, receipt_key: Number(doc.key), line_key: Number(line.key), item_code: line.item, uom: line.unit,
          qty: xbDec.text(quantity), unit_price: xbDec.text(sbNum(line.unit_price)) })),
        charges: charges.map(({ kind, amount }) => ({ kind, amount: text(amount) })),
        ...Object.fromEntries(Object.entries(amounts).map(([name, d]) => [name, text(d)])),
      } };
    }
  }
  return { stop: hand.length ? 'BY HAND' : 'WAITS', why: [...hand, ...wait].join('; ') };
}
// ==== END xb_stock_bills.js block "plan" ====

// ==== BEGIN xb_stock_bills.js block "queue" (generated: edit n8n-workflows/shared/xb_stock_bills.js, then run n8n-workflows/scripts/generate_stock_bills_code.py) ====
// The AutoCount poster's queue: one file per row and folder, all named <row_id>.json. The files are the truth, not the Sheet: what a
// row says about posting is worked out again on every run, so a run that broke off, or a cell that was typed over, mends itself.
const SB_QUEUE = ['approved', 'undo', 'results'];
const SB_APPROVED_SCHEMA = 'xb.ap_posting.approved.v3';
const SB_UNDO_SCHEMA = 'xb.ap_posting.undo.v1';
const SB_RESULT_SCHEMA = 'xb.ap_posting.result.v1';
// The files of the rows that were looked at: { files: [{ row_id, kind, file_id }], twice: [row_id] }.
function sbQueueFiles(files, rowIds, folderIds) {
  const wanted = new Set(rowIds);
  const found = new Map();
  for (const f of files) {
    const id = String(f.name || '').replace(/\.json$/, '');
    for (const [i, kind] of SB_QUEUE.entries()) {
      if (id + '.json' === f.name && wanted.has(id) && (f.parents || []).includes(folderIds[i])) found.set(id + '|' + kind, [...(found.get(id + '|' + kind) || []), { row_id: id, kind, file_id: f.id }]);
    }
  }
  const twice = new Set([...found.values()].filter((list) => list.length > 1).map(([f]) => f.row_id));
  return { files: [...found.values()].map(([f]) => f).filter((f) => !twice.has(f.row_id)), twice: [...twice] };
}
const sbIsTime = (value) => typeof value === 'string' && /(Z|[+-]\d\d:\d\d)$/.test(value) && Number.isFinite(Date.parse(value));
function sbJson(text) {
  try { const value = JSON.parse(text); return value && typeof value === 'object' && !Array.isArray(value) ? value : null; } catch (error) { return null; }
}
// An approved or undo file as this workflow writes it, or null: an empty or damaged one was never taken by the poster.
function sbSentFile(kind, text, rowId) {
  const f = sbJson(text);
  if (!f || f.row_id !== rowId) return null;
  if (kind === 'undo') return f.schema === SB_UNDO_SCHEMA && sbIsTime(f.requested_at) ? f : null;
  return f.schema === SB_APPROVED_SCHEMA && sbIsTime(f.approved_at) && sbText(f.check_id) && f.payload && typeof f.payload === 'object' ? f : null;
}
// The poster's answer, or null when it is not one.
function sbAnswer(text, rowId) {
  const r = sbJson(text);
  if (!r || r.schema !== SB_RESULT_SCHEMA || r.row_id !== rowId || !['DRY_RUN', 'HELD', 'POSTED', 'CANCELLED'].includes(r.status)) return null;
  const codes = r.reason === null || r.reason === undefined ? [] : String(r.reason).split(',');
  if (!codes.every((code) => /^[a-z0-9_]{1,64}$/.test(code)) || (r.approved_at && !sbIsTime(r.approved_at)) || (r.requested_at && !sbIsTime(r.requested_at))) return null;
  if (['POSTED', 'CANCELLED'].includes(r.status) && !/^[\x21-\x7e]{1,30}$/.test(String(r.ac2_doc_no || ''))) return null;
  if ((r.status === 'HELD' && !['auto', 'new_tick', 'by_hand'].includes(r.retry)) || (r.status === 'DRY_RUN' && !['post', 'hold'].includes(r.would))) return null;
  // When the poster last tried and could not read the approved file that is there now (it writes `at` anew on each such run), or ''.
  const unreadAt = r.approved_file_unreadable && sbIsTime(r.at) ? r.at : '';
  return { status: r.status, codes, retry: r.retry, would: r.would, doc: r.ac2_doc_no, approved_at: r.approved_at || '', requested_at: r.requested_at || '', unreadAt };
}
// Every reason why the poster holds a stock bill, in plain words. A fault of the poster itself is shown with its code.
const SB_POSTER_WORDS = {
  supplier_not_configured: 'this supplier is not set up in the poster', stock_supplier_off: 'this supplier is not switched on in the poster',
  creditor_not_found: 'AutoCount does not have this creditor code', creditor_inactive: 'the creditor is not active in AutoCount',
  before_from_date: 'the bill is dated before the start date of this supplier', invoice_date_in_future: 'the date of the bill is still to come',
  charge_item_not_set: 'accounts have not named an AutoCount item for its freight or charge', charge_item_not_usable: 'the AutoCount item for its freight or charge is missing, not active or a stock item',
  approval_withdrawn: 'the approval was taken back', creditor_not_the_suppliers: 'the poster has another creditor code for this supplier',
  tax_treatment_not_the_suppliers: 'the poster expects other GST from this supplier', billed_more_than_received: 'it bills more than was received',
  receipt_cancelled: 'the receipt was cancelled', receipt_line_gone: 'a line of the receipt is gone', receipt_changed: 'the receipt was changed after the check',
  receipt_has_gst: 'the receipt has GST, but this supplier charges none', receipt_tax_code_wrong: 'the receipt has the wrong tax code',
  receipt_inclusive_wrong: 'the GST-inclusive tick on the receipt is wrong', bill_cannot_be_judged: 'a value on the receipt cannot be read',
  bill_differs_from_receipt: 'the goods on the receipt do not give the total of the bill', bill_line_not_on_receipt: 'a line of the bill is not on the receipt',
  part_of_receipt_not_exact: 'it bills a part of the receipt, and it is not certain which', totals_do_not_fit: 'its amounts do not add up',
  gst_does_not_fit: 'its GST is not the one on the receipt', whole_bill_discount: 'it takes a discount off the whole bill', credit_note: 'it is a credit note',
  receipt_free_quantity: 'the receipt has free units', receipt_line_discount: 'the receipt has a discount on a line', receipt_too_precise: 'a price or quantity on the receipt has too many decimals',
  receipt_other_supplier: 'the receipt belongs to another supplier', receipt_already_billed: 'another invoice in AutoCount already bills these goods',
  supplier_invoice_no_used: 'AutoCount already has an invoice with this number', supplier_invoice_no_used_by_cancelled: 'a cancelled invoice in AutoCount keeps this number, and AutoCount does not take it twice',
  looks_like_another_invoice: 'AutoCount has an invoice of this supplier with the same total around the same date', marker_already_used: 'this row already has an invoice in AutoCount',
  currency_differs: 'the receipt is in another currency', currency_rate_invalid: 'the exchange rate on the receipt cannot be right', currency_rates_differ: 'its receipts have different exchange rates',
  invoice_no_too_long: 'its invoice number has more than 30 characters', invoice_no_unusable: 'its invoice number has no letter or digit', too_many_lines: 'it has too many lines',
  ac2_login_refused: 'AutoCount refused the login; it is tried again after midnight', approval_changed_after_tick: 'the file was changed after the tick',
  approved_file_unreadable: 'the poster cannot read the file of this approval',
};
const sbWhy = (codes) => codes.map((code) => SB_POSTER_WORDS[code]
  || (code.startsWith('ac2_refused_') ? 'AutoCount refused it (' : 'the poster could not finish it (') + code + ')').join('; ');
const SB_NEW_TICK = 'untick approve, wait until this note changes (the check at :50), then tick again';
const SB_SAYS = {
  by_hand: ['BY HAND', 'Key this bill in AutoCount by hand. The next check then finds it.'],
  new_tick: ['NOT POSTED', 'Put it right, then ' + SB_NEW_TICK + '.'],
  auto: ['HELD', 'It is tried again by itself and posted once that is put right. No new tick is needed.'],
};
// While suppliers are switched on one by one nobody puts these right for one bill, so staff do not wait for it.
const SB_KEY_AS_TODAY = ['supplier_not_configured', 'stock_supplier_off', 'before_from_date'];
// In sent_at beside BY HAND, so that emptying one of the two cells does not make the row forget it.
const SB_LEFT = 'left to staff';
// The words of a row whose approval counts until something stops the bill. When its file is deleted, it is sent again.
const SB_GOING = ['SENT', 'HELD', 'DRY RUN', 'NOT SENT'];
const SB_KEY_AGAIN = 'key the bill by hand with an ending such as -R1, then tick set_aside: the check does not find it under that number.';
function sbHeldNext(codes, retry) {
  if (retry === 'auto' && codes.some((code) => SB_KEY_AS_TODAY.includes(code))) return 'Staff key it in AutoCount, as today. Only if that changes first, the poster posts it by itself.';
  if (retry === 'by_hand' && codes.includes('supplier_invoice_no_used_by_cancelled')) return SB_KEY_AGAIN[0].toUpperCase() + SB_KEY_AGAIN.slice(1);
  return SB_SAYS[retry][1];
}
// What the row says about an answer to its approval that is not about an undo.
function sbAnswerSays({ status, codes, retry, would, doc }) {
  if (status === 'DRY_RUN') return ['DRY RUN', (would === 'post' ? 'Trial run: this bill would be posted.' : 'Trial run: this bill would not be posted: ' + (sbWhy(codes) || 'no reason given') + '.') + ' Nothing was written. Key it as today.'];
  if (status === 'HELD') return [SB_SAYS[retry][0], 'Not posted: ' + (sbWhy(codes) || 'no reason given') + '. ' + sbHeldNext(codes, retry)];
  if (status === 'CANCELLED') {
    return ['CANCELLED', doc + ' is cancelled in AutoCount.' + (codes.length ? ' Look at it there: something did not come back as it should (' + codes.join(', ') + ').' : '')
      + ' AutoCount keeps the number of the bill on it and does not take it twice, so ' + SB_KEY_AGAIN];
  }
  const wrong = codes.filter((code) => code !== 'rounding_difference' && !code.startsWith('undo_'));
  return ['POSTED', 'Posted as ' + doc + '.' + (codes.includes('rounding_difference') ? ' The total differs by a rounding.' : '')
    + (wrong.length ? ' Look at it in AutoCount now, something is not as planned: ' + wrong.join(', ') + '.' : '') + ' To cancel it, tick undo.'];
}
const sbShortTime = (iso) => (iso ? new Date(Date.parse(iso) + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ') : '');
// Keys in order at every level, as the poster hashes a payload. All its texts are printable ASCII, its numbers whole.
const sbInOrder = (v) => (Array.isArray(v) ? v.map(sbInOrder) : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sbInOrder(v[k])])) : v);

// One row: what goes to the poster now, and what the row says. `cells` is the row as it stands this minute, `look` what sbCheckAll
// said of it, `sent` its approved file, `undo` its undo file, `answer` the poster's. `unsure`: the answer could not be read.
// Returns { file: { kind, content }, says: { posting, posting_note, sent_at }, unsaved }: `unsaved` is said when the file was not saved.
// No `says` = the row keeps what it says.
function sbHandOver(rowId, cells, look, { sent, undo, answer, unsure }, nowIso) {
  const says = ([posting, note], at = sbShortTime(sent && sent.approved_at)) => ({ posting, posting_note: note, sent_at: at });
  const undoHint = cells.undo === true ? ' Undo works only when posting says POSTED: untick undo.' : '';
  // Since the comparison a person changed the row: what was compared does not count for it.
  const known = look.known && SB_PEOPLE.every((name) => cells[name] === look.seen[name]);
  // An answer to an earlier approval says nothing about this one. Only POSTED always counts: that invoice stands in AutoCount, and the
  // poster never takes a second approval while it does. An approval from that time is used up, so an undo after it counts for it too.
  // A hold that names no approval: the poster could not read the file twice in a row, and has no other answer for this row.
  const undone = Boolean(answer) && answer.status === 'CANCELLED' && (!sent || Date.parse(answer.requested_at) > Date.parse(sent.approved_at));
  const now = answer && (answer.status === 'POSTED' || undone || (sent && (answer.approved_at === sent.approved_at || (answer.status === 'HELD' && answer.approved_at === '')))) ? answer : null;
  if (unsure && ['POSTED', 'UNDO ASKED', 'UNDO NOT DONE'].includes(cells.posting)) return {};
  const approve = (payload) => {
    const body = sbInOrder(payload);
    return { kind: 'approved', content: { schema: SB_APPROVED_SCHEMA, kind: 'stock_pi', row_id: rowId, check_id: look.check_id, approved_at: nowIso, payload: body, payload_sha256: apSha256Text(JSON.stringify(body)) } };
  };
  const takeBack = () => {
    const body = sbInOrder({ ...sent.payload, withdrawn: true });
    return { kind: 'approved', content: { ...sent, payload: body, payload_sha256: apSha256Text(JSON.stringify(body)) } };
  };

  if (now && now.status === 'POSTED') {
    const asked = undo && !(Date.parse(undo.requested_at) <= Date.parse(now.approved_at)) ? undo : null;
    const refused = Boolean(asked) && now.requested_at === asked.requested_at && now.codes.some((code) => code.startsWith('undo_'));
    if (asked && !refused) return { says: says(['UNDO ASKED', 'The poster cancels ' + now.doc + ' on its next run. That cannot be called back.']) };
    // A tick counts only when the person saw the row say POSTED: one from before the posting, or one that was refused, is used up.
    const last = refused ? ' The last undo was refused (' + now.codes.join(', ') + ').' : '';
    if (cells.undo !== true) { const [posting, note] = sbAnswerSays(now); return { says: says([posting, note + last]) }; }
    if (cells.posting !== 'POSTED' && (cells.posting !== 'UNDO ASKED' || asked)) {
      return { says: says(['UNDO NOT DONE', 'Posted as ' + now.doc + ', and it is still in AutoCount.' + (last || ' Undo was ticked before the bill was posted, so it was not used.')
        + ' To cancel it, untick undo, wait until posting says POSTED (the check at :50), then tick undo again.']) };
    }
    return { file: { kind: 'undo', content: { schema: SB_UNDO_SCHEMA, row_id: rowId, requested_at: nowIso } },
      says: says(['UNDO ASKED', 'The poster cancels ' + now.doc + ' on its next run. That cannot be called back.']),
      unsaved: says(['POSTED', 'Posted as ' + now.doc + '. The undo could not be sent: the next check tries again.']) };
  }

  const live = Boolean(sent) && sent.payload.withdrawn !== true;
  const cancelled = Boolean(now) && now.status === 'CANCELLED';
  // One tick sends one file. When the file was taken back, its invoice was cancelled, or the bill was for staff to key or keyed already,
  // the tick is used up: nothing is sent until a check has seen approve unticked. Only that check writes the mark into sent_at. It names
  // the approval that ended and the row, so an empty cell, an older mark or one of another row proves nothing. Without its file a row
  // goes by what it says: a filled sent_at means that the bill went out, and only a row that says it is still on its way was not stopped.
  const mark = sent ? 'unticked after ' + sbShortTime(sent.approved_at) + ' (' + rowId + ')' : '';
  const left = sbText(cells.sent_at) === SB_LEFT;
  const forStaff = cells.posting === 'BY HAND' || left || cells.status === 'IN AUTOCOUNT';
  const wentOut = !sent && !left && sbText(cells.sent_at) !== '';
  const stopped = cells.approve === true && !live && !left && (sent ? sbText(cells.sent_at) !== mark
    : cancelled || cells.posting === 'WITHDRAWN' || (wentOut && !['BY HAND', ...SB_GOING].includes(cells.posting)));
  const usedUp = stopped || (cells.approve === true && forStaff);
  const aside = cells.set_aside === true;
  const tick = cells.approve === true && !aside && cells.undo !== true;
  const mine = live && tick && sbText(cells.approved_check) === sent.check_id;
  const keyed = known && look.status === 'IN AUTOCOUNT';
  const plan = known ? look.plan : null;
  const ready = known && tick && look.status === 'APPROVED' && Boolean(plan && plan.payload);
  // While the row still says SET ASIDE, a tick in set_aside closes it at once. A file sent now would be forgotten when the row cannot be
  // written, so the check that opens the row again sends nothing. The next one does.
  const wanted = ready && cells.status !== 'SET ASIDE';
  // The poster's last word on this file: whatever happens to the file now, it never posts.
  const over = Boolean(now) && now.status === 'HELD' && now.retry !== 'auto';
  // The poster tried since this tick and could not read the file. Its answer, if any, is about an earlier tick or an earlier look.
  const unread = Boolean(answer) && live && !over && Date.parse(answer.unreadAt) > Date.parse(sent.approved_at);
  // What a row without a file at the poster says, or null when it keeps what it says. A file that is taken back now uses up its tick
  // too, and so does a stop (undo or set aside) after an earlier file was taken back, or any stop after the file was deleted.
  const idle = () => {
    const spent = cells.approve === true && (live || usedUp || wentOut || (Boolean(sent) && !tick));
    const at = !spent ? mark : sent ? sbShortTime(sent.approved_at) : sbText(cells.sent_at);
    if (cancelled) { const [posting, note] = sbAnswerSays(now); return says([posting, note + (spent ? ' It is not sent again under this tick.' : '')], at); }
    if (keyed) return cells.posting === 'DRY RUN' ? null : says(['', ''], at);
    if (plan && plan.stop === 'BY HAND') return says(['BY HAND', 'The automation does not post this bill: ' + plan.why + '. Once it is approved, staff key it in AutoCount.' + undoHint], SB_LEFT);
    if (usedUp && forStaff && !stopped && !(aside && sent)) {
      if (aside) return says(['BY HAND', 'This row is set aside, so there is nothing to do here.' + undoHint], SB_LEFT);
      return says(['BY HAND', 'This bill was left to staff, or was in AutoCount already, so its tick sends nothing. Key it in AutoCount. If nobody does and the automation should post it: ' + SB_NEW_TICK + '.' + undoHint], SB_LEFT);
    }
    if (plan && plan.stop) {
      return says(['WAITS', 'The automation cannot post this bill yet: ' + plan.why + '. Once that is put right, '
        + (spent ? SB_NEW_TICK + '.' : 'the next check sends it, or asks for a new tick when the check has changed.') + undoHint], at);
    }
    // A row that is set aside is closed once the poster has given its last word, not before: it may be posting the bill right now.
    if (aside && over) return says(['', undoHint.trim()], at);
    if (ready && !wanted && !spent) return says(['NOT SENT', 'Approved, but this row was set aside until now. The next check sends the bill.'], at);
    if (sent || spent) return says(['WITHDRAWN', 'The approval was taken back. If the poster was faster, the next check says POSTED. To send the bill, ' + (spent ? SB_NEW_TICK : 'tick approve') + '.' + undoHint], at);
    return says(['', undoHint.trim()], at);
  };
  if (live && mine && (!known || wanted)) {
    // The poster's last word on this very approval stands, also in an hour in which its answer cannot be read.
    if (unsure && ['NOT POSTED', 'BY HAND', 'CANCELLED'].includes(cells.posting) && sbText(cells.sent_at) === sbShortTime(sent.approved_at)) return {};
    return { says: cancelled ? idle() : unread ? says(sbAnswerSays({ status: 'HELD', codes: ['approved_file_unreadable'], retry: 'auto' })) : now ? says(sbAnswerSays(now)) : says(['SENT', 'Approved and sent. The poster picks it up on its next run.' + (unsure ? ' Its answer could not be read.' : '')]) };
  }
  if (wanted && !usedUp && !unsure && !(cancelled && !sent)) {
    return { file: approve(plan.payload), says: says(['SENT', 'Approved and sent. The poster picks it up on its next run.'], sbShortTime(nowIso)),
      unsaved: says(['NOT SENT', 'Approved, but the file for the poster could not be saved. The next check tries again.'], live ? '' : mark) };
  }
  if (live) {
    return { file: takeBack(), says: idle(),
      unsaved: says(['NOT TAKEN BACK', 'The approval is gone, but the file at the poster could not be marked. The next check tries again; until then the bill can still be posted.']) };
  }
  return !known || unsure ? {} : { says: idle() };
}
// ==== END xb_stock_bills.js block "queue" ====
