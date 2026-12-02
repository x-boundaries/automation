'use strict';
// Tests for the XT intake sheet script (apps-script/xt_intake_sheet/Code.js) on a fake sheet.
// Run: node --test apps-script/xt_intake_sheet/tests/
// Fake data only: invented guests, example.com emails, invoice numbers INV-9000xx.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { World, runEdits } = require('./fake_apps_script.cjs');

const NEW = fs.readFileSync(path.join(__dirname, '..', 'Code.js'), 'utf8');
// The script as it was live before the lock (1 Dec 2026), kept to prove the race and that nothing else changed.
const OLD = fs.readFileSync(path.join(__dirname, 'onedit_before_lock.js'), 'utf8');

const BUSY = 'Not filled yet: the sheet was busy. Edit any cell in this row again to fill it. This note clears itself once the number is filled.';
const RESTAMP = 'Not updated yet: the invoice changed while the sheet was busy, so this number is still for the old invoice. Edit any cell in this row again to update it. This note clears itself once updated.';
// Columns: A Ready, B Row no., C Guest name, D Email, E Invoice, F Participant no., G Discount code.
const C = { ready: 1, rowNo: 2, name: 3, email: 4, invoice: 5, part: 6, code: 7 };
const HEADER = ['Ready', 'Row no.', 'Guest name', 'Email', 'Invoice no. (deposit)', 'Participant no. on booking', 'Discount code'];

// Two travellers on INV-900001 (the first already has a code); Ready checkboxes run down to row 12,
// as on the real sheet, so the sheet's last row is below the new rows.
function baseWorld(extraRows = {}) {
  const grid = [HEADER];
  for (let r = 2; r <= 12; r++) grid.push([false, '', '', '', '', '', '']);
  grid[1] = [false, 1, 'Guest Alpha', 'alpha@example.com', 'INV-900001', 1, 'XT-INV900001-01'];
  grid[2] = [false, 2, 'Guest Bravo', 'bravo@example.com', 'INV-900001', 2, ''];
  for (const [row, cells] of Object.entries(extraRows)) {
    for (const [col, v] of Object.entries(cells)) grid[row - 1][C[col] - 1] = v;
  }
  return new World({ grid, props: { 'pmax|INV-900001': '2', 'inv|1': 'INV-900001', 'inv|2': 'INV-900001' } });
}

const cell = (world, row, col) => world.cell(row, C[col]);
const writesTo = (world, row, col) => world.history.filter((h) => h.row === row && h.column === C[col]);
const noErrors = (runs) => runs.forEach((r) => assert.equal(r.error, null, `run ${r.index} failed: ${r.error}`));

// A new traveller: guest name typed in C4, then a new invoice in E4, about a second apart.
const NEW_ROW = { 4: { name: 'Guest Charlie', email: 'charlie@example.com', invoice: 'INV-900002' } };
const NEW_ROW_EDITS = [{ row: 4, column: C.name }, { row: 4, column: C.invoice }];

async function opsOf(source, edits) {
  const runs = await runEdits({ source, world: baseWorld(NEW_ROW), edits: [edits[0]] });
  return runs[0].ops.length;
}

test('old script: overlapping runs stamp Participant no. 2 on a brand-new invoice (the bug)', async () => {
  const seen = [];
  const n = await opsOf(OLD, NEW_ROW_EDITS);
  for (const first of [0, 1]) {
    for (let k = 0; k <= n; k++) {
      const world = baseWorld(NEW_ROW);
      noErrors(await runEdits({ source: OLD, world, edits: NEW_ROW_EDITS, schedule: [{ run: first, ops: k }, { run: 1 - first, ops: Infinity }] }));
      seen.push({ part: cell(world, 4, 'part'), writes: writesTo(world, 4, 'part').map((h) => `${h.from}->${h.to}`) });
    }
  }
  const bad = seen.filter((s) => s.part !== 1);
  assert.ok(bad.length > 0, 'expected at least one interleaving to stamp a wrong number');
  // The sheet's edit history shows the same as the live cell did: "Added 1", then "Replaced 1 with 2".
  assert.ok(bad.some((s) => s.part === 2 && s.writes.join(' ') === '->1 1->2'), JSON.stringify(bad));
});

test('new script: every interleaving of two quick edits stamps Row no. 3 and Participant no. 1 exactly once', async () => {
  const n = await opsOf(NEW, NEW_ROW_EDITS);
  for (const first of [0, 1]) {
    for (let k = 0; k <= n; k++) {
      const world = baseWorld(NEW_ROW);
      noErrors(await runEdits({ source: NEW, world, edits: NEW_ROW_EDITS, schedule: [{ run: first, ops: k }, { run: 1 - first, ops: Infinity }] }));
      const where = `first=${first} k=${k}`;
      assert.equal(cell(world, 4, 'part'), 1, where);
      assert.equal(cell(world, 4, 'rowNo'), 3, where);
      assert.deepEqual(writesTo(world, 4, 'part').map((h) => h.to), [1], where);
      assert.deepEqual(writesTo(world, 4, 'rowNo').map((h) => h.to), [3], where);
      assert.equal(world.props['pmax|INV-900002'], '1', where);
      assert.equal(world.props['inv|3'], 'INV-900002', where);
      assert.deepEqual(world.notes, {}, where);
      assert.equal(world.lockHolder, null, where);
    }
  }
});

test('new script: three overlapping edits in random orders still stamp once (seeded)', async () => {
  let seed = 355;
  const rand = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
  const edits = [{ row: 4, column: C.name }, { row: 4, column: C.email }, { row: 4, column: C.invoice }];
  for (let i = 0; i < 40; i++) {
    const world = baseWorld(NEW_ROW);
    noErrors(await runEdits({ source: NEW, world, edits, schedule: (eligible) => eligible[Math.floor(rand() * eligible.length)] }));
    assert.deepEqual(writesTo(world, 4, 'part').map((h) => h.to), [1], `iteration ${i}`);
    assert.deepEqual(writesTo(world, 4, 'rowNo').map((h) => h.to), [3], `iteration ${i}`);
    assert.equal(world.props['pmax|INV-900002'], '1');
  }
});

test('new script: lock not available leaves both numbers blank with a note; the next edit of the row fills them and clears the notes', async () => {
  const world = baseWorld(NEW_ROW);
  world.notes['4,' + C.email] = 'owner note, not touched';
  world.lockHolder = 'external';
  const propsBefore = { ...world.props };
  const runs = await runEdits({ source: NEW, world, edits: [{ row: 4, column: C.invoice }] });
  noErrors(runs);
  assert.ok(runs[0].ops.includes('lock.try:timeout'));
  assert.equal(cell(world, 4, 'rowNo'), '');
  assert.equal(cell(world, 4, 'part'), '');
  assert.equal(world.history.length, 0, 'no number written without the lock');
  assert.deepEqual(world.props, propsBefore);
  assert.equal(world.notes['4,' + C.rowNo], BUSY);
  assert.equal(world.notes['4,' + C.part], BUSY);

  // Later the lock is free; the consultant edits the row's Email (not the invoice).
  world.lockHolder = null;
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 4, column: C.email, oldValue: 'charlie@example.com' }] }));
  assert.equal(cell(world, 4, 'rowNo'), 3);
  assert.equal(cell(world, 4, 'part'), 1);
  assert.equal(world.props['pmax|INV-900002'], '1');
  assert.deepEqual(world.notes, { ['4,' + C.email]: 'owner note, not touched' });
});

test('new script: lock not available never overwrites an existing note on the blank cell', async () => {
  const world = baseWorld(NEW_ROW);
  world.notes['4,' + C.part] = 'owner note';
  world.lockHolder = 'external';
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 4, column: C.invoice }] }));
  assert.equal(world.notes['4,' + C.part], 'owner note');
  assert.equal(world.notes['4,' + C.rowNo], BUSY);
});

test('new script: an invoice change on a codeless stamped row while the lock is busy is noted, and the next edit of the row re-stamps it', async () => {
  // INV-900003 already has participants 1 and 2 (rows 4 and 5); row 3 (INV-900001, participant 2, no code)
  // has its invoice typed over as INV-900003.
  const world = baseWorld({
    3: { invoice: 'INV-900003' },
    4: { rowNo: 3, name: 'Guest Charlie', invoice: 'INV-900003', part: 1 },
    5: { rowNo: 4, name: 'Guest Delta', invoice: 'INV-900003', part: 2 },
  });
  Object.assign(world.props, { 'pmax|INV-900003': '2', 'inv|3': 'INV-900003', 'inv|4': 'INV-900003' });
  world.lockHolder = 'external';
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 3, column: C.invoice, oldValue: 'INV-900001' }] }));
  assert.equal(cell(world, 3, 'part'), 2, 'no number written without the lock');
  assert.equal(world.props['inv|2'], 'INV-900001');
  assert.equal(world.notes['3,' + C.part], RESTAMP);

  // The lock is free again. An edit of another row must not clear the note: row 3 is not fixed yet.
  world.lockHolder = null;
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 5, column: C.email }] }));
  assert.equal(cell(world, 3, 'part'), 2);
  assert.equal(world.notes['3,' + C.part], RESTAMP);

  // The next edit of any cell in row 3 (here its Email) re-stamps it for its current invoice and clears the note.
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 3, column: C.email, oldValue: 'bravo@example.com' }] }));
  assert.equal(cell(world, 3, 'part'), 3);
  assert.equal(world.props['inv|2'], 'INV-900003');
  assert.equal(world.props['pmax|INV-900003'], '3');
  assert.deepEqual(world.notes, {});
});

test('new script: a row that already has a Participant no. is never stamped again', async () => {
  const cases = [
    { name: 'email edit', edits: [{ row: 3, column: C.email, oldValue: 'old@example.com' }] },
    { name: 'same invoice typed again', edits: [{ row: 3, column: C.invoice, oldValue: 'INV-900001' }] },
    { name: 'guest name edit', edits: [{ row: 3, column: C.name, oldValue: 'Guest B' }] },
    { name: 'two overlapping edits on the row', edits: [{ row: 3, column: C.name }, { row: 3, column: C.invoice, oldValue: 'INV-900001' }] },
  ];
  for (const c of cases) {
    const n = c.edits.length > 1 ? 20 : 0;
    for (let k = 0; k <= n; k++) {
      const world = baseWorld();
      noErrors(await runEdits({ source: NEW, world, edits: c.edits, schedule: [{ run: 0, ops: k }, { run: c.edits.length - 1, ops: Infinity }] }));
      assert.equal(cell(world, 3, 'part'), 2, c.name);
      assert.equal(cell(world, 3, 'rowNo'), 2, c.name);
      assert.equal(world.history.length, 0, `${c.name}: no cell written`);
      assert.equal(world.props['pmax|INV-900001'], '2', c.name);
    }
  }
  // Only an edit of the invoice cell uses the old value or a clash to decide a re-stamp; an edit of another
  // cell goes by the remembered invoice alone (here none is remembered yet, as before the first locked run).
  const forgotten = [
    { name: 'email edit, nothing remembered', rows: {}, edit: { row: 3, column: C.email, oldValue: 'old@example.com' } },
    { name: 'email edit on a row that clashes with another', rows: { 4: { rowNo: 3, name: 'Guest Charlie', invoice: 'INV-900001', part: 2 } },
      edit: { row: 4, column: C.email, oldValue: 'old@example.com' } },
  ];
  for (const c of forgotten) {
    const world = baseWorld(c.rows);
    for (const k of Object.keys(world.props)) if (k.startsWith('inv|')) delete world.props[k];
    noErrors(await runEdits({ source: NEW, world, edits: [c.edit] }));
    assert.equal(world.history.length, 0, `${c.name}: no cell written`);
  }
});

test('new script: an edit that does not touch the invoice', async () => {
  // A row with an invoice and a blank Participant no. (left blank earlier) is filled by an Email edit.
  let world = baseWorld({ 4: { name: 'Guest Charlie', invoice: 'INV-900001', rowNo: 3 } });
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 4, column: C.email }] }));
  assert.equal(cell(world, 4, 'part'), 3);
  assert.equal(world.props['pmax|INV-900001'], '3');
  // A row with a guest name but no invoice gets its Row no. only.
  world = baseWorld({ 4: { name: 'Guest Delta' } });
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 4, column: C.email }] }));
  assert.equal(cell(world, 4, 'rowNo'), 3);
  assert.equal(cell(world, 4, 'part'), '');
  // A stamped row: nothing changes.
  world = baseWorld();
  noErrors(await runEdits({ source: NEW, world, edits: [{ row: 2, column: C.email, oldValue: 'a@example.com' }] }));
  assert.equal(world.history.length, 0);
});

test('new script: one edit at a time gives the same sheet and stored numbers as the old script', async () => {
  const cases = [
    { name: 'new row typed as one block', rows: NEW_ROW, edits: [{ row: 4, column: C.name, numColumns: 3 }],
      expect: (w) => { assert.equal(cell(w, 4, 'rowNo'), 3); assert.equal(cell(w, 4, 'part'), 1); } },
    { name: 'paste of 3 rows on an existing invoice, numbered in one pass',
      rows: { 4: { name: 'Guest C', invoice: 'INV-900001' }, 5: { name: 'Guest D', invoice: 'INV-900001' }, 6: { name: 'Guest E', invoice: 'INV-900001' } },
      edits: [{ row: 4, column: C.name, numRows: 3, numColumns: 3 }],
      expect: (w) => { assert.deepEqual([4, 5, 6].map((r) => cell(w, r, 'part')), [3, 4, 5]); assert.deepEqual([4, 5, 6].map((r) => cell(w, r, 'rowNo')), [3, 4, 5]); } },
    { name: 'invoice changed on a row without a code gets a new number for the new invoice',
      rows: { 3: { invoice: 'INV-900002' } }, edits: [{ row: 3, column: C.invoice, oldValue: 'INV-900001' }],
      expect: (w) => { assert.equal(cell(w, 3, 'part'), 1); assert.equal(w.props['inv|2'], 'INV-900002'); } },
    { name: 'invoice typed over on a row with a code keeps its number',
      rows: { 2: { invoice: 'INV-900002' } }, edits: [{ row: 2, column: C.invoice, oldValue: 'INV-900001' }],
      expect: (w) => { assert.equal(cell(w, 2, 'part'), 1); } },
    { name: 'a deleted traveller\'s number is not given again',
      rows: NEW_ROW, props: { 'pmax|INV-900002': '5' }, edits: [{ row: 4, column: C.invoice }],
      expect: (w) => { assert.equal(cell(w, 4, 'part'), 6); assert.equal(w.props['pmax|INV-900002'], '6'); } },
    { name: 'another tab is ignored', sheetName: 'How to use', rows: NEW_ROW, edits: [{ row: 4, column: C.invoice }],
      expect: (w) => { assert.equal(w.history.length, 0); } },
  ];
  for (const c of cases) {
    const result = {};
    for (const [label, source] of [['old', OLD], ['new', NEW]]) {
      const world = baseWorld(c.rows);
      Object.assign(world.props, c.props || {});
      noErrors(await runEdits({ source, world, edits: c.edits, sheetName: c.sheetName }));
      c.expect(world);
      result[label] = { grid: world.grid, props: world.props };
    }
    assert.deepEqual(result.new, result.old, c.name);
  }
});
