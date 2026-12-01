// XT intake (Travellers tab): fills Row no. once when a Guest name is entered, and stamps Participant no. once when an Invoice no. is entered (next number for that invoice, never reused); neither changes afterwards, except a row with no Discount code whose invoice is changed gets a new Participant no.; the n8n XT workflow does not depend on this script.
var XT_HEADERS = { rowNo: 'Row no.', name: 'Guest name', invoice: 'Invoice no. (deposit)', part: 'Participant no. on booking', code: 'Discount code' };

function onEdit(e) {
  if (!e || !e.range) return;
  var sheet = e.range.getSheet();
  if (sheet.getName() !== 'Travellers') return;
  var firstRow = Math.max(e.range.getRow(), 2);
  var lastRow = e.range.getLastRow();
  if (lastRow < firstRow) return;
  // Columns are found by their header text in row 1, never by letter.
  var lastCol = sheet.getLastColumn();
  var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0].map(function (h) { return String(h).trim(); });
  var col = {};
  for (var key in XT_HEADERS) {
    col[key] = header.indexOf(XT_HEADERS[key]);
    if (col[key] < 0) return;
  }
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

  // 2. Participant no.: stamped once per row.
  var rowKey = function (r) { return typeof r[col.rowNo] === 'number' ? 'inv|' + r[col.rowNo] : ''; };
  var invoiceEdited = e.range.getColumn() <= col.invoice + 1 && e.range.getLastColumn() >= col.invoice + 1;
  var singleCell = e.range.getNumRows() === 1 && e.range.getNumColumns() === 1;
  var todo = [];
  for (var row2 = firstRow; row2 <= lastEdited; row2++) {
    var r2 = data[row2 - 2];
    var inv2 = invoiceOf(r2);
    if (inv2 === '') continue;
    if (blank(r2[col.part])) { todo.push(row2); continue; }
    if (!invoiceEdited || !blank(r2[col.code])) continue; // a row with a Discount code is never re-stamped
    // Another row already has this invoice and number (a row outside this edit, or an earlier Row no. inside
    // it), so a sort or a paste of the same values changes nothing.
    var clash = data.some(function (o, i) {
      var inEdit = i + 2 >= firstRow && i + 2 <= lastRow;
      return i !== row2 - 2 && invoiceOf(o) === inv2 && String(o[col.part]).trim() === String(r2[col.part]).trim()
        && (!inEdit || Number(o[col.rowNo]) < Number(r2[col.rowNo]));
    });
    var k2 = rowKey(r2), changed;
    if (k2 && given[k2] !== undefined) changed = given[k2] !== inv2 || clash;
    else if (singleCell && e.oldValue !== undefined) changed = String(e.oldValue).trim() !== inv2 || clash;
    else changed = clash; // nothing remembered yet and no old value (a paste)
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
}
