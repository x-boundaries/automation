'use strict';
// Fake Google Sheet, document properties and document lock for the XT intake sheet script.
//
// Each onEdit run executes in its own worker thread, so runs really overlap the way Apps Script
// executions do. Every call that touches shared state (sheet reads and writes, notes, properties,
// the lock, flush) is a blocking message to the main thread, which owns the one shared "world" and
// decides, by a schedule, which waiting run goes next. That lets a test place one run's steps
// between another run's steps at any point, and reproduce a race deterministically.
//
// Like real Sheets, a run's cell writes are buffered: its own reads see them, other runs see them
// only after SpreadsheetApp.flush(). Worst case for the end of a run: the lock is released first
// and the run's unflushed writes reach the sheet only a few steps of another run later.

const { Worker, isMainThread, parentPort, workerData } = require('node:worker_threads');
const vm = require('node:vm');

const BUF_BYTES = 1 << 20;
// Unflushed writes of a finished run reach the sheet only after this many steps of other runs: enough
// for the next run to take the lock and read the whole tab first (the worst case flush() prevents).
const LATE_STEPS = 6;

if (!isMainThread) runWorker();

// ---------------------------------------------------------------- worker side (one onEdit run)
function runWorker() {
  const ctrl = new Int32Array(workerData.sab, 0, 2); // [answered?, answer length]
  const bytes = new Uint8Array(workerData.sab, 8);
  const call = (op, args) => {
    Atomics.store(ctrl, 0, 0);
    parentPort.postMessage({ type: 'call', op, args });
    Atomics.wait(ctrl, 0, 0);
    const len = Atomics.load(ctrl, 1);
    const answer = JSON.parse(Buffer.from(bytes.slice(0, len)).toString('utf8'));
    if (answer.error) throw new Error(answer.error);
    return answer.value;
  };

  function Range(row, column, numRows, numColumns) {
    return {
      getSheet: () => sheet,
      getRow: () => row,
      getColumn: () => column,
      getLastRow: () => row + numRows - 1,
      getLastColumn: () => column + numColumns - 1,
      getNumRows: () => numRows,
      getNumColumns: () => numColumns,
      getValues: () => call('getValues', [row, column, numRows, numColumns]),
      getNotes: () => call('getNotes', [row, column, numRows, numColumns]),
      setValue: (v) => { if (numRows !== 1 || numColumns !== 1) throw new Error('setValue on a block'); call('setValue', [row, column, v]); },
      setNote: (n) => { if (numRows !== 1 || numColumns !== 1) throw new Error('setNote on a block'); call('setNote', [row, column, n]); },
    };
  }
  const sheet = {
    getName: () => workerData.sheetName,
    getLastRow: () => call('getLastRow', []),
    getLastColumn: () => call('getLastColumn', []),
    getRange: (row, column, numRows = 1, numColumns = 1) => Range(row, column, numRows, numColumns),
  };
  const ed = workerData.edit;
  const e = { range: Range(ed.row, ed.column, ed.numRows || 1, ed.numColumns || 1) };
  if (ed.oldValue !== undefined) e.oldValue = ed.oldValue;

  const context = vm.createContext({
    SpreadsheetApp: { flush: () => call('flush', []) },
    PropertiesService: {
      getDocumentProperties: () => ({
        getProperties: () => call('props.get', []),
        setProperties: (p) => call('props.set', [p]),
      }),
    },
    LockService: {
      getDocumentLock: () => ({
        tryLock: (ms) => call('lock.try', [ms]),
        waitLock: (ms) => { if (!call('lock.try', [ms])) throw new Error('Lock timeout'); },
        releaseLock: () => call('lock.release', []),
      }),
    },
  });
  let error = null;
  try {
    vm.runInContext(workerData.source, context, { filename: workerData.filename });
    vm.runInContext('onEdit', context)(e);
  } catch (err) {
    error = String(err && err.stack || err);
  }
  parentPort.postMessage({ type: 'done', error });
}

// ---------------------------------------------------------------- main side (the shared world)
const key = (r, c) => r + ',' + c;

class World {
  constructor({ grid, props = {}, notes = {}, lockHolder = null }) {
    this.grid = grid.map((r) => r.slice()); // grid[0] is sheet row 1
    this.width = grid[0].length;
    this.props = Object.assign({}, props);
    this.notes = Object.assign({}, notes); // 'row,col' -> text
    this.lockHolder = lockHolder; // a run index, 'external' or null
    this.history = []; // committed value changes: { run, row, column, from, to }
    this.late = []; // writes of runs that ended without flush, committed after another run's next step
  }
  cell(r, c) { const row = this.grid[r - 1]; return row && row[c - 1] !== undefined ? row[c - 1] : ''; }
  put(r, c, v) {
    while (this.grid.length < r) this.grid.push(new Array(this.width).fill(''));
    this.grid[r - 1][c - 1] = v;
  }
  commit(run, writes) {
    for (const w of writes) {
      if (w.kind === 'value') {
        const from = this.cell(w.row, w.column);
        this.put(w.row, w.column, w.value);
        this.history.push({ run, row: w.row, column: w.column, from, to: w.value });
      } else if (w.note === '') delete this.notes[key(w.row, w.column)];
      else this.notes[key(w.row, w.column)] = w.note;
    }
  }
  // What one run sees: the committed sheet plus its own unflushed writes.
  view(pending) {
    const values = new Map(), notes = new Map();
    for (const w of pending) (w.kind === 'value' ? values : notes).set(key(w.row, w.column), w.kind === 'value' ? w.value : w.note);
    return {
      value: (r, c) => (values.has(key(r, c)) ? values.get(key(r, c)) : this.cell(r, c)),
      note: (r, c) => (notes.has(key(r, c)) ? notes.get(key(r, c)) : (this.notes[key(r, c)] || '')),
      lastRow: () => {
        let last = 0;
        for (let r = 1; r <= this.grid.length; r++) if (this.grid[r - 1].some((v) => String(v) !== '')) last = r;
        for (const w of pending) if (w.kind === 'value' && String(w.value) !== '' && w.row > last) last = w.row;
        return last;
      },
    };
  }
}

// Serve a run's request. Returns { value } or { blocked: true } (lock held by someone else).
function serve(world, run, op, args) {
  const v = world.view(run.pending);
  switch (op) {
    case 'getLastRow': return { value: v.lastRow() };
    case 'getLastColumn': return { value: world.width };
    case 'getValues': case 'getNotes': {
      const [r0, c0, nr, nc] = args, out = [];
      for (let r = r0; r < r0 + nr; r++) {
        const row = [];
        for (let c = c0; c < c0 + nc; c++) row.push(op === 'getValues' ? v.value(r, c) : v.note(r, c));
        out.push(row);
      }
      return { value: out };
    }
    case 'setValue': run.pending.push({ kind: 'value', row: args[0], column: args[1], value: args[2] }); return { value: null };
    case 'setNote': run.pending.push({ kind: 'note', row: args[0], column: args[1], note: args[2] }); return { value: null };
    case 'flush': world.commit(run.index, run.pending); run.pending = []; return { value: null };
    case 'props.get': return { value: Object.assign({}, world.props) };
    case 'props.set': Object.assign(world.props, args[0]); return { value: null };
    case 'lock.try':
      if (world.lockHolder === null || world.lockHolder === run.index) { world.lockHolder = run.index; return { value: true }; }
      return { blocked: true };
    case 'lock.release': if (world.lockHolder === run.index) world.lockHolder = null; return { value: null };
    default: throw new Error('unknown op ' + op);
  }
}

// Run several onEdit calls against one world.
//   source:   the script text; edits: [{ row, column, numRows?, numColumns?, oldValue? }], one run each
//   schedule: [{ run, ops }] serve run `run` for `ops` steps (Infinity = to its end), in order; or
//             a function (eligibleRunIndexes, world) -> run index, for random interleavings.
//   After the schedule (or when its run is waiting for the lock) the lowest-numbered run that can go
//   next goes. When every run left is waiting for a lock that nobody running will release (held
//   'external'), the lowest-numbered one gets "timed out" (tryLock answers false).
async function runEdits({ source, filename = 'Code.js', sheetName = 'Travellers', world, edits, schedule = [] }) {
  const runs = edits.map((edit, index) => {
    const sab = new SharedArrayBuffer(8 + BUF_BYTES);
    const worker = new Worker(__filename, { workerData: { sab, source, filename, sheetName, edit } });
    return { index, sab, worker, request: null, done: false, error: null, pending: [], served: 0, ops: [] };
  });
  const answer = (run, payload) => {
    const raw = Buffer.from(JSON.stringify(payload), 'utf8');
    if (raw.length > BUF_BYTES) throw new Error('answer too large');
    new Uint8Array(run.sab, 8).set(raw);
    const ctrl = new Int32Array(run.sab, 0, 2);
    Atomics.store(ctrl, 1, raw.length);
    Atomics.store(ctrl, 0, 1);
    Atomics.notify(ctrl, 0);
  };
  const steps = Array.isArray(schedule) ? schedule.map((s) => ({ run: s.run, left: s.ops })) : [];
  const pick = typeof schedule === 'function' ? schedule : null;

  await new Promise((resolve, reject) => {
    const advance = () => {
      try {
        while (true) {
          const alive = runs.filter((r) => !r.done);
          if (alive.length === 0) {
            for (const late of world.late.splice(0)) world.commit(late.run, late.writes);
            return resolve();
          }
          if (alive.some((r) => !r.request)) return; // a run is still working locally
          const blocked = (r) => serveBlocked(r);
          const eligible = alive.filter((r) => !blocked(r));
          let run;
          if (eligible.length === 0) {
            run = alive[0];
            run.request = null;
            run.ops.push('lock.try:timeout');
            answer(run, { value: false });
            continue;
          }
          while (steps.length && (steps[0].left <= 0 || runs[steps[0].run].done)) steps.shift();
          if (pick) run = runs[pick(eligible.map((r) => r.index), world)];
          else if (steps.length && eligible.includes(runs[steps[0].run])) { run = runs[steps[0].run]; steps[0].left -= 1; }
          else run = eligible[0];
          const { op, args } = run.request;
          run.request = null;
          const result = serve(world, run, op, args);
          run.served += 1;
          run.ops.push(op);
          for (const late of world.late.slice()) {
            if (late.run === run.index || --late.after > 0) continue;
            world.late.splice(world.late.indexOf(late), 1);
            world.commit(late.run, late.writes);
          }
          answer(run, { value: result.value });
        }
      } catch (err) { reject(err); }
    };
    const serveBlocked = (r) => r.request.op === 'lock.try' && world.lockHolder !== null && world.lockHolder !== r.index;
    for (const run of runs) {
      run.worker.on('message', (msg) => {
        if (msg.type === 'call') { run.request = { op: msg.op, args: msg.args }; }
        else if (msg.type === 'done') {
          run.done = true;
          run.error = msg.error;
          // Apps Script releases a run's lock when it ends; its unflushed writes may land after that.
          if (world.lockHolder === run.index) world.lockHolder = null;
          if (run.pending.length) world.late.push({ run: run.index, writes: run.pending.splice(0), after: LATE_STEPS });
        }
        advance();
      });
      run.worker.on('error', reject);
    }
  });
  await Promise.all(runs.map((r) => r.worker.terminate()));
  return runs.map((r) => ({ index: r.index, error: r.error, ops: r.ops }));
}

module.exports = { World, runEdits };
