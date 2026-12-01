// XT intake (Travellers tab): fills Row no. once when a Guest name is entered, and stamps Participant no. once when an Invoice no. is entered (next number for that invoice, never reused); neither changes afterwards, except a row with no Discount code whose invoice is changed gets a new Participant no.; the n8n XT workflow does not depend on this script.
// One run at a time: every run takes the document lock before it reads or writes, so two quick edits can never stamp the same row twice. A run that cannot get the lock writes no number; it leaves a note on the cell it would have filled or re-stamped, and the next edit of any cell in that row does it.
var XT_HEADERS = { rowNo: 'Row no.', name: 'Guest name', invoice: 'Invoice no. (deposit)', part: 'Participant no. on booking', code: 'Discount code' };
// Simple triggers stop after 30 s; runs take about 3-7 s, so a run waits at most 15 s for the one before it.
var XT_LOCK_WAIT_MS = 15000;
var XT_BUSY_NOTE = 'Not filled yet: the sheet was busy. Edit any cell in this row again to fill it. This note clears itself once the number is filled.';
var XT_BUSY_RESTAMP_NOTE = 'Not updated yet: the invoice changed while the sheet was busy, so this number is still for the old invoice. Edit any cell in this row again to update it. This note clears itself once updated.';

function onEdit(e) {
  if (!e || !e.range) return;
  var sheet = e.range.getSheet();
  if (sheet.getName() !== 'Travellers') return;
  var firstRow = Math.max(e.range.getRow(), 2);
  var lastRow = e.range.getLastRow();
  if (lastRow < firstRow) return;
  var lock = LockService.getDocumentLock();
  if (!lock || !lock.tryLock(XT_LOCK_WAIT_MS)) {
    xtMarkBusy_(e, sheet, firstRow, lastRow);
    return;
  }
  try {
    xtStamp_(e, sheet, firstRow, lastRow);
    SpreadsheetApp.flush(); // the next run reads these numbers only after the lock is released
  } finally {
    lock.releaseLock();
  }
}

// Columns are found by their header text in row 1, never by letter; null if one is missing.
function xtColumns_(sheet) {
  var lastCol = sheet.getLastColumn();
  var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0].map(function (h) { return String(h).trim(); });
  var col = { lastCol: lastCol };
  for (var key in XT_HEADERS) {
    col[key] = header.indexOf(XT_HEADERS[key]);
    if (col[key] < 0) return null;
  }
  return col;
}

// Runs only while holding the lock, so everything below reads the sheet and the stored numbers as the last run left them.
function xtStamp_(e, sheet, firstRow, lastRow) {
  var col = xtColumns_(sheet);
  if (!col) return;
  var lastCol = col.lastCol;
  var count = sheet.getLastRow() - 1;
  if (count < 1) return;
  var data = sheet.getRange(2, 1, count, lastCol).getValues(); // data[i] is sheet row i + 2
  var blank = function (v) { return String(v).trim() === ''; };
  var invoiceOf = function (r) { return String(r[col.invoice]).trim(); };
  var lastEdited = Math.min(lastRow, count + 1);
  // The document's properties remember, per invoice, the highest Participant no. ever given ('pmax|<invoice>',
  // so a deleted row's number is not given again) and, per Row no., the invoice its Participant no. was given
  // for ('inv|<Row no.>', so a changed invoice is seen even after a paste or sort).
  var props = PropertiesService.getDocumentProperties();
  var given = props.getProperties();
  var save = {};

  // 1. Row no.: the next number for each edited row that has a Guest name and no Row no.
  var maxRowNo = 0;
  data.forEach(function (r) { var v = r[col.rowNo]; if (typeof v === 'number' && v > maxRowNo) maxRowNo = v; });
  maxRowNo = Math.floor(maxRowNo);
  for (var row = firstRow; row <= lastEdited; row++) {
    var r1 = data[row - 2];
    if (!blank(r1[col.name]) && blank(r1[col.rowNo])) {
      maxRowNo += 1;
      r1[col.rowNo] = maxRowNo;
      sheet.getRange(row, col.rowNo + 1).setValue(maxRowNo);
      delete given['inv|' + maxRowNo]; // a number freed by a deleted last row: forget that row's invoice
    }
  }

  // 2. Participant no.: stamped once per row; a row that already has one keeps it.
  var rowKey = function (r) { return xtRowKey_(r, col); };
  var invoiceEdited = xtInvoiceEdited_(e, col);
  var singleCell = e.range.getNumRows() === 1 && e.range.getNumColumns() === 1;
  var todo = [];
  for (var row2 = firstRow; row2 <= lastEdited; row2++) {
    var r2 = data[row2 - 2];
    var inv2 = invoiceOf(r2);
    if (inv2 === '') continue;
    if (blank(r2[col.part])) { todo.push(row2); continue; }
    if (!blank(r2[col.code])) continue; // a row with a Discount code is never re-stamped
    var k2 = rowKey(r2), known2 = k2 ? given[k2] : undefined, changed;
    if (!invoiceEdited) {
      // Another cell of the row: re-stamp only if the invoice is not the one its number was given for
      // (an invoice change whose own run found the sheet busy).
      changed = known2 !== undefined && known2 !== inv2;
    } else {
      // Another row already has this invoice and number (a row outside this edit, or an earlier Row no. inside
      // it), so a sort or a paste of the same values changes nothing.
      var clash = data.some(function (o, i) {
        var inEdit = i + 2 >= firstRow && i + 2 <= lastRow;
        return i !== row2 - 2 && invoiceOf(o) === inv2 && String(o[col.part]).trim() === String(r2[col.part]).trim()
          && (!inEdit || Number(o[col.rowNo]) < Number(r2[col.rowNo]));
      });
      if (known2 !== undefined) changed = known2 !== inv2 || clash;
      else if (singleCell && e.oldValue !== undefined) changed = String(e.oldValue).trim() !== inv2 || clash;
      else changed = clash; // nothing remembered yet and no old value (a paste)
    }
    if (changed) { r2[col.part] = ''; todo.push(row2); }
  }
  var top = {};
  data.forEach(function (r) {
    var inv = invoiceOf(r), p = Number(String(r[col.part]).trim());
    if (inv !== '' && !blank(r[col.part]) && p > (top[inv] || 0)) top[inv] = p;
  });
  // Several new rows in one paste are numbered in Row no. order.
  todo.sort(function (a, b) {
    var ra = Number(data[a - 2][col.rowNo]) || Infinity, rb = Number(data[b - 2][col.rowNo]) || Infinity;
    return ra === rb ? a - b : ra - rb;
  });
  todo.forEach(function (row3) {
    var r3 = data[row3 - 2], inv3 = invoiceOf(r3);
    var next = Math.floor(Math.max(top[inv3] || 0, Number(given['pmax|' + inv3]) || 0)) + 1;
    top[inv3] = next;
    r3[col.part] = next;
    sheet.getRange(row3, col.part + 1).setValue(next);
    if (rowKey(r3)) save[rowKey(r3)] = inv3;
  });
  for (var inv4 in top) {
    if (top[inv4] > (Number(given['pmax|' + inv4]) || 0)) save['pmax|' + inv4] = String(top[inv4]);
  }
  // Rows numbered before this script (or before they had a Row no.): remember their invoice as it is now.
  data.forEach(function (r) {
    var k = rowKey(r);
    if (k && given[k] === undefined && save[k] === undefined && invoiceOf(r) !== '' && !blank(r[col.part])) save[k] = invoiceOf(r);
  });
  if (Object.keys(save).length) props.setProperties(save);

  // 3. A note left by a run that could not get the lock goes once its cell is filled, or once the row's
  // Participant no. is for its current invoice.
  var known = function (r) { var k = rowKey(r); return save[k] !== undefined ? save[k] : given[k]; };
  [col.rowNo, col.part].forEach(function (c) {
    var notes = sheet.getRange(2, c + 1, count, 1).getNotes();
    for (var i = 0; i < count; i++) {
      var r = data[i], note = notes[i][0];
      var done = note === XT_BUSY_NOTE ? !blank(r[c])
        : note === XT_BUSY_RESTAMP_NOTE && c === col.part && (!rowKey(r) || invoiceOf(r) === '' || known(r) === invoiceOf(r));
      if (done) sheet.getRange(i + 2, c + 1).setNote('');
    }
  });
}

function xtRowKey_(r, col) { return typeof r[col.rowNo] === 'number' ? 'inv|' + r[col.rowNo] : ''; }

function xtInvoiceEdited_(e, col) { return e.range.getColumn() <= col.invoice + 1 && e.range.getLastColumn() >= col.invoice + 1; }

// No lock: write no number. Note each blank Row no. or Participant no. this edit would have filled, and each
// codeless row whose invoice this edit changed away from the one its number was given for, so the consultant
// sees it and edits the row again; an existing note is never overwritten. Reading needs no lock.
function xtMarkBusy_(e, sheet, firstRow, lastRow) {
  var col = xtColumns_(sheet);
  if (!col) return;
  var last = Math.min(lastRow, sheet.getLastRow());
  if (last < firstRow) return;
  var n = last - firstRow + 1;
  var rows = sheet.getRange(firstRow, 1, n, col.lastCol).getValues();
  var blank = function (v) { return String(v).trim() === ''; };
  var notes = {};
  notes[col.rowNo] = sheet.getRange(firstRow, col.rowNo + 1, n, 1).getNotes();
  notes[col.part] = sheet.getRange(firstRow, col.part + 1, n, 1).getNotes();
  var given = xtInvoiceEdited_(e, col) ? PropertiesService.getDocumentProperties().getProperties() : null;
  for (var i = 0; i < n; i++) {
    var r = rows[i], inv = String(r[col.invoice]).trim(), k = xtRowKey_(r, col), note = null;
    if (!blank(r[col.name]) && blank(r[col.rowNo]) && notes[col.rowNo][i][0] === '') sheet.getRange(firstRow + i, col.rowNo + 1).setNote(XT_BUSY_NOTE);
    if (inv === '') continue;
    if (blank(r[col.part])) note = XT_BUSY_NOTE;
    else if (given && blank(r[col.code]) && k && given[k] !== undefined && given[k] !== inv) note = XT_BUSY_RESTAMP_NOTE;
    if (note && notes[col.part][i][0] === '') sheet.getRange(firstRow + i, col.part + 1).setNote(note);
  }
}
