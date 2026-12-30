// A made-up product sheet, shared folder, email log and the committed workflows the item import calls, for tests/intake_whole_run.js.
// Used by tests/test_item_sheet_reader_workflow.py and tests/test_item_results_mail_workflow.py. No network, no n8n, no AutoCount:
// every item, price and address comes from the test.
//
// Google Drive finds a file by its name and folder, hands out its content, and stores what is uploaded with its size and SHA-256.
// Google Sheets answers a read of a row or of whole columns and refuses everything else, so a write to a sheet fails the test.
'use strict';
const crypto = require('crypto');
const fs = require('fs');

const load = (path) => JSON.parse(fs.readFileSync(path, 'utf8'));
let made = 0;
const columnNumber = (letters) => [...letters].reduce((sum, letter) => sum * 26 + letter.charCodeAt(0) - 64, 0) - 1;

module.exports = ({ walker, copy, clock, SenderWorld, noAnswer }) => {
  // The senders' own Gmail and log, plus the sheet with the addresses.
  class MailWorld extends SenderWorld {
    constructor() { super({}); this.fixedClock = true; this.recipients = null; this.listFaults = []; this.listReads = 0; }
    http(step, request) {
      const url = new URL(request.url);
      if (url.hostname !== 'sheets.googleapis.com') return super.http(step, request);
      if (request.method !== 'GET') throw new Error('the list of addresses is only read');
      this.listReads += 1;
      const passing = this.listFaults.shift(); // one for each try, then the list answers
      if (passing) return { statusCode: passing, body: { error: { message: 'secret detail' } } };
      if (this.recipients === 'lost') throw noAnswer('ECONNRESET');
      if (!Array.isArray(this.recipients)) return { statusCode: this.recipients || 404, body: { error: { message: 'secret detail' } } };
      this.listUrl = request.url;
      return { statusCode: 200, body: { values: copy(this.recipients) } };
    }
  }

  class ItemWorld {
    constructor(story) {
      Object.assign(this, { files: {}, sheet: [], tab: 'Example Tab', faults: [], runner: null, codeRuns: {}, requests: [], sent: [], state: [],
        tableDown: [], loseAfter: null, down: [], fixedClock: true, columnsOf: story.columns, stateTable: story.state_table });
      this.workflows = Object.fromEntries(Object.entries(story.calls).map(([step, one]) => [step, { ...one, workflow: load(one.path) }]));
      this.mail = new MailWorld();
      this.senderSettings = {};
    }
    put(name, folder, content, more) {
      const id = (more && more.id) || 'made-up-file-' + String(++made).padStart(4, '0');
      this.files[id] = { id, name, parents: [folder], trashed: false, content, ...more };
      return id;
    }
    http(step, request) {
      this.requests.push({ step, method: request.method, url: request.url });
      const fault = this.faults.find((one) => one.step === step && one.times !== 0); // `times`: so many tries fail, then it answers
      if (fault && fault.times) fault.times -= 1;
      if (fault && fault.lost) throw noAnswer('ECONNRESET');
      if (fault && fault.move) { const [from, to] = fault.move; for (const row of this.sheet) row.splice(to, 0, row.splice(from, 1)[0]); }
      if (fault && fault.status) return { statusCode: fault.status, body: { error: { message: 'secret detail' } } };
      const url = new URL(request.url);
      const query = { ...Object.fromEntries(url.searchParams), ...request.query };
      if (url.hostname === 'sheets.googleapis.com') return this.sheets(request, url);
      if (url.hostname !== 'www.googleapis.com') throw new Error('unknown call: ' + request.url);
      return this.drive(request, url, query);
    }
    sheets(request, url) {
      if (request.method !== 'GET') throw new Error('the product sheet is never written: ' + request.method);
      const asked = /^\/v4\/spreadsheets\/([^/]+)\/values(?::batchGet|\/(.+))$/.exec(url.pathname);
      if (!asked || asked[1] !== 'made-up-sheet-0001') return { statusCode: 404, body: { error: {} } };
      if (url.searchParams.get('valueRenderOption') !== 'UNFORMATTED_VALUE') throw new Error('the values must be the cells\' own, not how they look');
      const read = (range) => {
        const found = /^'(.+)'!(?:1:1|([A-Z]+):([A-Z]+))$/.exec(range);
        if (!found || found[1].replace(/''/g, "'") !== this.tab) throw new Error('range not understood: ' + range);
        if (!found[2]) return { values: [copy(this.sheet[0] || [])] };
        if (found[2] !== found[3]) throw new Error('one column at a time');
        const cells = this.sheet.map((row) => { const cell = row[columnNumber(found[2])]; return cell === undefined || cell === null ? '' : cell; });
        while (cells.length && cells.at(-1) === '') cells.pop(); // Google leaves out the empty end of a column
        return cells.length ? { values: [copy(cells)] } : {};
      };
      if (asked[2]) return { statusCode: 200, body: read(decodeURIComponent(asked[2])) };
      return { statusCode: 200, body: { valueRanges: url.searchParams.getAll('ranges').map(read) } };
    }
    drive(request, url, query) {
      const id = url.pathname.split('/').pop();
      const shown = (file) => ({ id: file.id, name: file.name, parents: copy(file.parents), trashed: file.trashed,
        size: String(file.content.length), sha256Checksum: crypto.createHash('sha256').update(file.content).digest('hex') });
      if (url.pathname === '/drive/v3/files' && request.method === 'GET') {
        const wanted = /^name = '([^']+)' and '([^']+)' in parents and trashed = false$/.exec(query.q);
        if (!wanted) throw new Error('search not understood: ' + query.q);
        return { statusCode: 200, body: { incompleteSearch: false, files: Object.values(this.files)
          .filter((file) => file.name === wanted[1] && file.parents.includes(wanted[2]) && !file.trashed).map(({ id: one, name }) => ({ id: one, name })) } };
      }
      if (url.pathname === '/drive/v3/files' && request.method === 'POST') {
        return { statusCode: 200, body: { id: this.put(request.body.name, request.body.parents[0], Buffer.alloc(0)) } };
      }
      const file = this.files[id];
      if (!file) return { statusCode: 404, body: { error: {} } };
      if (url.pathname.startsWith('/upload/') && request.method === 'PATCH') { file.content = Buffer.from(request.body); return { statusCode: 200, body: { id } }; }
      if (request.method !== 'GET') throw new Error('unknown call: ' + request.method + ' ' + request.url);
      return query.alt === 'media' ? { statusCode: 200, file: file.content } : { statusCode: 200, body: shown(file) };
    }
    dataTable(operation, given, limit, { table, filters }, item) {
      if (table !== this.stateTable) throw new Error('unknown table ' + table);
      this.errorBeside = this.tableDown.includes(operation) && this.echo === 'beside';
      if (this.errorBeside) return [{}];
      if (this.tableDown.includes(operation)) {
        // n8n hands the input on as the result for some table errors, an error item for others, or an empty item with the error beside it.
        if (this.echo) return [copy(item.json)];
        throw new Error('data table not reachable');
      }
      const fits = (row) => filters.conditions.every((one) => {
        if (one.condition !== 'eq' || !(one.keyName in this.columnsOf)) throw new Error('filter not handled: ' + JSON.stringify(one));
        return row[one.keyName] === one.keyValue;
      });
      if (operation === 'get') return copy(this.state.filter(fits));
      if (operation !== 'upsert') throw new Error('table operation not handled: ' + operation);
      for (const [key, value] of Object.entries(given)) {
        if (typeof value !== this.columnsOf[key]) throw new Error('column ' + key + ' takes a ' + this.columnsOf[key] + ', not ' + JSON.stringify(value));
      }
      if (this.loseAfter !== null && this.loseAfter-- <= 0) throw new Error('data table not reachable'); // saves this many more rows
      const known = this.state.filter(fits);
      if (known.length) known.forEach((row) => Object.assign(row, given));
      else this.state.push({ id: this.state.length + 1, ...given });
      return copy(this.state.filter(fits));
    }
    async send(step, request) {
      if (this.down.includes(step)) throw new Error('the workflow did not run');
      const { workflow, as } = this.workflows[step];
      const world = as === 'sender' ? this.mail : Object.assign(Object.create(this), { runner: null, codeRuns: {} });
      if (as === 'sender') this.mail.codeRuns = {};
      const posted = this.mail.emails.length;
      const { answer } = await walker(workflow, world, as === 'sender' ? this.senderSettings : {})('When Called By Another Workflow', [{ json: copy(request) }], '4321');
      this.sent.push({ step, request: copy(request), answer, emails: this.mail.emails.slice(posted) });
      return answer;
    }
  }

  // One story: a list of things that happen. Every run of the workflow gives one snapshot.
  async function play(story) {
    const workflow = load(story.workflow);
    const world = new ItemWorld(story);
    const shots = [];
    for (const [what, given] of story.events) {
      if (what === 'at') clock.ahead = Date.parse(given) - clock.now();
      else if (what === 'file') {
        Object.values(world.files).filter((file) => file.name === given.name && !given.another).forEach((file) => { delete world.files[file.id]; });
        if (given.content !== null) world.put(given.name, given.folder, Buffer.from(given.content, 'base64'));
      } else if (what === 'mail') Object.assign(world.mail, given);
      else if (what === 'set') Object.assign(world, given);
      else if (what === 'run') {
        const from = { sent: world.sent.length, requests: world.requests.length };
        Object.assign(world, { codeRuns: {} });
        const run = await walker(workflow, world, { ...story.settings, ...given.settings })(given.start || story.start, [{ json: given.item || {} }], String(5000 + shots.length));
        shots.push({ ...run, sent: copy(world.sent.slice(from.sent)), requests: copy(world.requests.slice(from.requests)), state: copy(world.state),
          log: copy(world.mail.rows), list_reads: world.mail.listReads,
          files: Object.fromEntries(Object.values(world.files).map((file) => [file.name, file.content.toString('base64')])) });
      } else throw new Error('unknown event: ' + what);
    }
    return shots;
  }
  return { play };
};
