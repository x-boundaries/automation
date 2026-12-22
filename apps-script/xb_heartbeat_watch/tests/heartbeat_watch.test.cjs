'use strict';
// Tests for the XB heartbeat watch (apps-script/xb_heartbeat_watch/Code.js) on a fake mailbox.
// Run: node --test apps-script/xb_heartbeat_watch/tests/
// Fake data only: the account address is owner@example.com, every message is invented.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const CODE = fs.readFileSync(path.join(__dirname, '..', 'Code.js'), 'utf8');
const HOUR = 60 * 60 * 1000;
// Mon 21 Dec 2026, 09:05 SGT (01:05 UTC): the daily run.
const NOW = Date.UTC(2026, 11, 21, 1, 5);

// One fake account: threads of messages, labels, sent mail and project triggers.
function world(threads, triggers = []) {
  const sent = [];
  const labels = {};
  const created = [];
  const deleted = [];
  const searches = [];
  const fakeThreads = threads.map((messages, index) => ({
    index, labels: [], read: false, archived: false,
    getMessages: () => messages.map((m) => ({ getSubject: () => m.subject, getDate: () => new Date(m.at) })),
    addLabel(label) { this.labels.push(label.name); },
    markRead() { this.read = true; },
    moveToArchive() { this.archived = true; },
  }));
  const builder = (handler) => {
    const spec = { handler };
    const chain = {
      timeBased: () => chain,
      atHour: (h) => { spec.hour = h; return chain; },
      everyDays: (d) => { spec.days = d; return chain; },
      inTimezone: (z) => { spec.zone = z; return chain; },
      create: () => { created.push(spec); return spec; },
    };
    return chain;
  };
  const sandbox = {
    Date: class extends Date {
      constructor(...args) { if (args.length) super(...args); else super(NOW); }
      static now() { return NOW; }
    },
    GmailApp: {
      search: (query, start, max) => { searches.push({ query, start, max }); return fakeThreads; },
      getUserLabelByName: (name) => labels[name] || null,
      createLabel: (name) => { labels[name] = { name }; return labels[name]; },
    },
    MailApp: { sendEmail: (to, subject, body) => sent.push({ to, subject, body }) },
    Session: { getEffectiveUser: () => ({ getEmail: () => 'owner@example.com' }) },
    Utilities: {
      // Enough of formatDate for the one pattern the script uses, in SGT (no daylight saving time).
      formatDate: (date, zone, pattern) => {
        assert.equal(zone, 'Asia/Singapore');
        assert.equal(pattern, 'EEE d MMM yyyy, HH:mm');
        const d = new Date(date.getTime() + 8 * HOUR);
        const day = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][d.getUTCDay()];
        const mon = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][d.getUTCMonth()];
        return day + ' ' + d.getUTCDate() + ' ' + mon + ' ' + d.getUTCFullYear() + ', ' + d.toISOString().slice(11, 16);
      },
    },
    ScriptApp: {
      getProjectTriggers: () => triggers.map((t) => ({ getHandlerFunction: () => t.handler, id: t.id })),
      deleteTrigger: (t) => deleted.push(t.id),
      newTrigger: builder,
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(CODE, sandbox);
  return { sandbox, sent, labels, created, deleted, searches, threads: fakeThreads };
}

const beat = (hoursAgo, day = '2026-12-21') => ({ subject: '[XB heartbeat] OK ' + day, at: NOW - hoursAgo * HOUR });

test('a heartbeat from this morning: nothing is sent and the heartbeats are filed away', () => {
  const w = world([[beat(2.1)], [beat(26.1, '2026-12-20')]]);
  assert.equal(w.sandbox.checkHeartbeat(), 'ok');
  assert.deepEqual(w.sent, []);
  for (const t of w.threads) assert.deepEqual([t.labels, t.read, t.archived], [['XB heartbeat'], true, true]);
  // The label is made once and reused.
  assert.deepEqual(Object.keys(w.labels), ['XB heartbeat']);
  assert.equal(w.searches.length, 1);
});

test('no heartbeat for more than 25 hours: one MISSING email to this account', () => {
  const w = world([[beat(26 + 5 / 60, '2026-12-20')]]); // sent Sun 07:00 SGT
  assert.equal(w.sandbox.checkHeartbeat(), 'missing');
  assert.equal(w.sent.length, 1);
  const mail = w.sent[0];
  assert.equal(mail.to, 'owner@example.com');
  assert.equal(mail.subject, '[XB heartbeat watch] MISSING: no heartbeat from the server PC');
  assert.match(mail.body, /in the last 25 hours\./);
  assert.match(mail.body, /The last heartbeat arrived Sun 20 Dec 2026, 07:00 SGT\./);
  assert.match(mail.body, /Next: forward this email to Claude\./);
  // The old heartbeat is still filed away.
  assert.equal(w.threads[0].archived, true);
});

test('an empty mailbox: MISSING, saying none arrived in 3 days', () => {
  const w = world([]);
  assert.equal(w.sandbox.checkHeartbeat(), 'missing');
  assert.match(w.sent[0].body, /No heartbeat arrived in the last 3 days\./);
  assert.deepEqual(w.labels, {});
});

test('only the exact heartbeat subject counts; other mail is never filed away', () => {
  const lookalikes = [
    { subject: '[XB heartbeat watch] MISSING: no heartbeat from the server PC', at: NOW - 1 * HOUR },
    { subject: 'Re: [XB heartbeat] OK 2026-12-21', at: NOW - 1 * HOUR },
    { subject: '[XB heartbeat] OK 2026-12-21 extra', at: NOW - 1 * HOUR },
    { subject: '[XB heartbeat] FAIL 2026-12-21', at: NOW - 1 * HOUR },
    { subject: '[XB health] OK 12 jobs 2026-12-21', at: NOW - 1 * HOUR },
  ];
  const w = world(lookalikes.map((m) => [m]));
  assert.equal(w.sandbox.checkHeartbeat(), 'missing');
  for (const t of w.threads) assert.deepEqual([t.labels, t.read, t.archived], [[], false, false]);
});

test('a thread that mixes a heartbeat with other mail counts but is left in place', () => {
  const w = world([[beat(2), { subject: 'Re: [XB heartbeat] OK 2026-12-21', at: NOW - 1 * HOUR }]]);
  assert.equal(w.sandbox.checkHeartbeat(), 'ok');
  assert.deepEqual(w.sent, []);
  assert.equal(w.threads[0].archived, false);
});

test('the 25-hour edge: exactly 25 hours old is still OK, one minute more is MISSING', () => {
  assert.equal(world([[beat(25)]]).sandbox.checkHeartbeat(), 'ok');
  assert.equal(world([[beat(25 + 1 / 60)]]).sandbox.checkHeartbeat(), 'missing');
});

test('installDailyTrigger leaves exactly one daily trigger at 09:00 SGT', () => {
  const w = world([], [{ handler: 'checkHeartbeat', id: 'old-1' }, { handler: 'checkHeartbeat', id: 'old-2' },
    { handler: 'somethingElse', id: 'keep' }]);
  w.sandbox.installDailyTrigger();
  assert.deepEqual(w.deleted, ['old-1', 'old-2']);
  assert.deepEqual(w.created, [{ handler: 'checkHeartbeat', hour: 9, days: 1, zone: 'Asia/Singapore' }]);
});

test('the script holds no address and no other system code', () => {
  assert.doesNotMatch(CODE, /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);
  assert.match(CODE, /const SUBJECT_TAG = '\[XB heartbeat\]';/);
});
