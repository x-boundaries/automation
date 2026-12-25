'use strict';
// Tests for the XB heartbeat watch (apps-script/xb_heartbeat_watch/Code.js) on a fake mailbox.
// Run: node --test apps-script/xb_heartbeat_watch/tests/
// Fake data only: the account is owner@example.com, the heartbeat sender n8n@example.com, every message is invented.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const CODE = fs.readFileSync(path.join(__dirname, '..', 'Code.js'), 'utf8');
const HOUR = 60 * 60 * 1000;
// Mon 21 Dec 2026, 09:05 SGT (01:05 UTC): the daily run.
const NOW = Date.UTC(2026, 11, 21, 1, 5);
const SENDER = 'n8n@example.com';
const FROM = 'XB Automation <n8n@example.com>';

// One fake account: threads of messages, labels, sent mail, project triggers and the script's settings.
function world(threads, triggers = [], properties = { HEARTBEAT_SENDER: SENDER }) {
  const sent = [];
  const labels = {};
  const created = [];
  const deleted = [];
  const searches = [];
  const fakeThreads = threads.map((messages, index) => ({
    index, labels: [], read: false, archived: false,
    getMessages: () => messages.map((m) => ({
      getSubject: () => m.subject, getDate: () => new Date(m.at), getFrom: () => ('from' in m ? m.from : FROM),
    })),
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
    PropertiesService: {
      getScriptProperties: () => ({ getProperty: (name) => (name in properties ? properties[name] : null) }),
    },
    MailApp: { sendEmail: (to, subject, body, options) => sent.push({ to, subject, body, options }) },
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

const beat = (hoursAgo, day = '21 Dec 2026') => ({
  subject: '[ XB Heartbeat ] Server PC Is Running, ' + day, at: NOW - hoursAgo * HOUR,
});
const oldBeat = (hoursAgo, day = '2026-12-21') => ({ subject: '[XB heartbeat] OK ' + day, at: NOW - hoursAgo * HOUR });

test('the older subject counts as well, alone or next to a new one', () => {
  for (const threads of [[[oldBeat(2.1)]], [[beat(2.1)], [oldBeat(26.1, '2026-12-20')]],
    [[beat(2.1), oldBeat(26.1, '2026-12-20')]]]) {
    const w = world(threads);
    assert.equal(w.sandbox.checkHeartbeat(), 'ok');
    assert.deepEqual(w.sent, []);
    for (const t of w.threads) assert.deepEqual([t.labels, t.read, t.archived], [['XB heartbeat'], true, true]);
  }
  const late = world([[oldBeat(26, '2026-12-20')]]);
  assert.equal(late.sandbox.checkHeartbeat(), 'missing');
  assert.equal(late.threads[0].archived, true);
});

test('the older subject from another sender does not count either', () => {
  const w = world([[{ ...oldBeat(2), from: 'Someone <someone@example.org>' }]]);
  assert.equal(w.sandbox.checkHeartbeat(), 'missing');
  assert.match(w.sent[0].body, /1 email with the heartbeat subject came from another sender/);
  assert.equal(w.threads[0].archived, false);
});

test('a heartbeat from this morning: nothing is sent and the heartbeats are filed away', () => {
  const w = world([[beat(2.1)], [beat(26.1, '20 Dec 2026')]]);
  assert.equal(w.sandbox.checkHeartbeat(), 'ok');
  assert.deepEqual(w.sent, []);
  for (const t of w.threads) assert.deepEqual([t.labels, t.read, t.archived], [['XB heartbeat'], true, true]);
  // The label is made once and reused.
  assert.deepEqual(Object.keys(w.labels), ['XB heartbeat']);
  assert.equal(w.searches.length, 1);
});

test('no heartbeat for more than 25 hours: one email to this account', () => {
  const w = world([[beat(26 + 5 / 60, '20 Dec 2026')]]); // sent Sun 07:00 SGT
  assert.equal(w.sandbox.checkHeartbeat(), 'missing');
  assert.equal(w.sent.length, 1);
  const mail = w.sent[0];
  assert.equal(mail.to, 'owner@example.com');
  assert.equal(mail.subject, '[ XB Heartbeat Watch ] No Heartbeat from the Server PC');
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
    { subject: '[ XB Heartbeat Watch ] No Heartbeat from the Server PC', at: NOW - 1 * HOUR },
    { subject: '[XB heartbeat watch] MISSING: no heartbeat from the server PC', at: NOW - 1 * HOUR },
    { subject: 'Re: [ XB Heartbeat ] Server PC Is Running, 21 Dec 2026', at: NOW - 1 * HOUR },
    { subject: '[ XB Heartbeat ] Server PC Is Running, 21 Dec 2026 extra', at: NOW - 1 * HOUR },
    { subject: '[ XB Heartbeat ] Server PC Is Running, 2026-12-21', at: NOW - 1 * HOUR },
    { subject: '[ XB Heartbeat ] Server PC Is Running, 21 Foo 2026', at: NOW - 1 * HOUR },
    { subject: '[ XB Heartbeat ] Server PC Is Running', at: NOW - 1 * HOUR },
    { subject: '[ XB Heartbeat ] OK 2026-12-21', at: NOW - 1 * HOUR },
    { subject: '[XB heartbeat] Server PC Is Running, 21 Dec 2026', at: NOW - 1 * HOUR },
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
  const w = world([[beat(2), { subject: 'Re: [ XB Heartbeat ] Server PC Is Running, 21 Dec 2026', at: NOW - 1 * HOUR }]]);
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

test('a heartbeat subject from any other sender does not count, is not filed away, and the email says so', () => {
  const others = [
    'Someone <someone@example.org>',
    'someone@example.org',
    '"n8n@example.com" <someone@example.org>', // the expected address only as the shown name
    'n8n@example.com <someone@example.org>',
    '"XB <n8n@example.com>" <someone@example.org>',
    'someone@example.org, n8n@example.com', // more than one sender
    '<someone@example.org>, <n8n@example.com>',
    'XB Automation <xn8n@example.com>',
    'XB Automation <n8n@example.com.test>',
    '',
  ];
  for (const from of others) {
    const w = world([[{ ...beat(2), from }]]);
    assert.equal(w.sandbox.checkHeartbeat(), 'missing', from);
    assert.equal(w.sent.length, 1, from);
    assert.match(w.sent[0].body, /1 email with the heartbeat subject came from another sender and was not counted\./, from);
    assert.match(w.sent[0].body, /HEARTBEAT_SENDER/, from);
    assert.deepEqual([w.threads[0].labels, w.threads[0].read, w.threads[0].archived], [[], false, false], from);
  }
});

test('the expected sender counts with or without a shown name, in any letter case', () => {
  for (const from of ['n8n@example.com', '<n8n@example.com>', 'XB Automation <N8N@Example.com>',
    '"XB, Automation" <n8n@example.com>']) {
    const w = world([[{ ...beat(2), from }]], [], { HEARTBEAT_SENDER: '  N8n@example.com ' });
    assert.equal(w.sandbox.checkHeartbeat(), 'ok', from);
    assert.deepEqual(w.sent, [], from);
    assert.equal(w.threads[0].archived, true, from);
  }
});

test('a thread with a heartbeat and a lookalike from another sender counts but is left in place', () => {
  const w = world([[beat(2), { ...beat(1), from: 'someone@example.org' }]]);
  assert.equal(w.sandbox.checkHeartbeat(), 'ok');
  assert.equal(w.threads[0].archived, false);
});

test('without a usable sender setting the check emails NOT SET UP and no trigger is made', () => {
  for (const properties of [{}, { HEARTBEAT_SENDER: '' }, { HEARTBEAT_SENDER: 'not an address' },
    { HEARTBEAT_SENDER: 'a@example.com, b@example.com' }]) {
    const w = world([[beat(2)]], [{ handler: 'checkHeartbeat', id: 'old-1' }], properties);
    assert.equal(w.sandbox.checkHeartbeat(), 'not_set_up');
    assert.equal(w.sent.length, 1);
    assert.equal(w.sent[0].to, 'owner@example.com');
    assert.equal(w.sent[0].subject, '[ XB Heartbeat Watch ] Not Set Up: Heartbeat Sender Missing');
    assert.match(w.sent[0].body, /HEARTBEAT_SENDER/);
    assert.equal(w.threads[0].archived, false);
    assert.throws(() => w.sandbox.installDailyTrigger(), /HEARTBEAT_SENDER/);
    assert.deepEqual([w.deleted, w.created], [[], []]);
  }
});

test('both emails keep their plain text word for word and get the shared design as HTML', () => {
  const foot = ['', '--', 'XB heartbeat watch (Apps Script in this account, checks daily at about 9:00 SGT).'];
  const missing = world([[beat(26 + 5 / 60, '20 Dec 2026')], [{ ...beat(2), from: 'someone@example.org' }]]);
  missing.sandbox.checkHeartbeat();
  assert.equal(missing.sent[0].body, [
    'No [ XB Heartbeat ] email came from the server PC in the last 25 hours.',
    'The last heartbeat arrived Sun 20 Dec 2026, 07:00 SGT.',
    '1 email with the heartbeat subject came from another sender and was not counted. If the sending address has changed, '
      + 'update the script property HEARTBEAT_SENDER.',
    '', 'The server PC may be off or asleep, n8n may have stopped, or the XB Ops Alert Email sender may be broken.',
    'Next: forward this email to Claude.', ...foot].join('\n'));
  const setup = world([[beat(2)]], [], {});
  setup.sandbox.checkHeartbeat();
  assert.equal(setup.sent[0].body, [
    'The heartbeat was not checked: the script property HEARTBEAT_SENDER is missing or is not one email address.',
    'Next: in the Apps Script project "XB heartbeat watch", open Project Settings, Script Properties, and set '
      + 'HEARTBEAT_SENDER to the address the [ XB Heartbeat ] emails come from.', ...foot].join('\n'));
  const pages = [[missing.sent[0], 'XB Heartbeat Watch: No Heartbeat from the Server PC', 'FAIL', 'Forward this email to Claude.'],
    [setup.sent[0], 'XB Heartbeat Watch: Not Set Up: Heartbeat Sender Missing', 'WARN', 'In the Apps Script project']];
  for (const [mail, title, status, next] of pages) {
    const html = mail.options.htmlBody.replace(/<span style="white-space:nowrap">(.*?)<\/span>/g, '$1');
    for (const part of ['max-width:960px', 'background:#0f1e3d', '>' + title + '</div>', '>' + status + '</span>',
      'Mon 21 Dec 2026, 09:05 SGT', '<strong>Next:</strong> ' + next, 'HEARTBEAT_SENDER', foot[2] + '</div>']) {
      assert.ok(html.includes(part), part);
    }
    // The property is typed by hand, so its name stays exactly as it is and is no code for the small print.
    assert.ok(!html.includes('heartbeat sender') && !html.includes('Codes:'));
    assert.deepEqual(Object.keys(mail.options), ['htmlBody']);
  }
});

test('when the HTML cannot be built the plain email still goes out', () => {
  const w = world([]);
  vm.runInContext('xbRenderAlert = function () { throw new Error("broken"); };', w.sandbox);
  assert.equal(w.sandbox.checkHeartbeat(), 'missing');
  assert.equal(w.sent.length, 1);
  assert.match(w.sent[0].body, /Next: forward this email to Claude\./);
  assert.equal(w.sent[0].options, undefined);
});

test('the script holds no address and no other system code', () => {
  assert.doesNotMatch(CODE, /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/);
  assert.match(CODE, /const SUBJECT_TAG = '\[ XB Heartbeat \]';/);
});
