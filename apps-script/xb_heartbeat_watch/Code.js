// XB heartbeat watch: the off-PC check of the server PC (#325 row 5, owner decision INT-AUT325-001).
//
// What it is for: n8n on the server PC sends one small email every day at 07:00 SGT, subject
// "[ XB Heartbeat ] Server PC Is Running, 21 Dec 2026" (workflow XB Heartbeat, through XB Ops Alert Email). The
// older subject, "[XB heartbeat] OK 2026-12-21", counts too: the sender may be on either version. If the server PC is off,
// n8n has stopped or the sender is broken, nothing on the PC can say so. This script runs in the owner's own
// Google account, outside the PC, once a day at about 09:00 SGT:
//   - a heartbeat from the last 25 hours found: it files the heartbeat emails away (label "XB heartbeat",
//     archived, marked read) and sends nothing;
//   - none found: it emails the owner (this same account) one "[ XB Heartbeat Watch ] No Heartbeat from the Server PC" email.
// Only an email from the expected sender counts. That address is the script property HEARTBEAT_SENDER, which the
// owner fills in once (Project Settings, Script Properties); without it the check emails "Not Set Up" instead.
// Inputs: the mailbox and that setting. Outputs: labels on heartbeat threads, and at most one email a day to this account.
// Who acts: the owner forwards a "No Heartbeat" email to Claude. Setup: README.md in this folder (paste, fill in
// HEARTBEAT_SENDER, run installDailyTrigger once, allow once). Addresses are never written here: the alert goes to the account the
// script runs in.

const SUBJECT_TAG = '[ XB Heartbeat ]';
// The exact subject of a heartbeat: today's style, or the older one.
const HEARTBEAT_RE = new RegExp('^(?:\\[ XB Heartbeat \\] Server PC Is Running, \\d{1,2} '
  + '(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \\d{4}'
  + '|\\[XB heartbeat\\] OK \\d{4}-\\d{2}-\\d{2})$');
const LABEL_NAME = 'XB heartbeat';
const ALERT_SUBJECT = '[ XB Heartbeat Watch ] No Heartbeat from the Server PC';
const SETUP_SUBJECT = '[ XB Heartbeat Watch ] Not Set Up: Heartbeat Sender Missing';
const SENDER_PROPERTY = 'HEARTBEAT_SENDER';
// n8n sends at 07:00 and this runs at about 09:00: today's heartbeat is about 2 hours old, yesterday's 26.
const MAX_AGE_HOURS = 25;
const RUN_HOUR = 9;
const TIME_ZONE = 'Asia/Singapore';
const HANDLER = 'checkHeartbeat';

// The one address in a From line ("Name <address>" or a bare address), in lower case. '' when there is none or
// more than one. A shown name never counts, even when it looks like an address.
function addressOf(from) {
  const unquoted = String(from || '').replace(/"(?:[^"\\]|\\.)*"/g, '').trim();
  const match = /^[^<>,]*<([^<>\s@,"]+@[^<>\s@,"]+)>$/.exec(unquoted) || /^([^<>\s@,"]+@[^<>\s@,"]+)$/.exec(unquoted);
  return match ? match[1].toLowerCase() : '';
}

// The expected sender from the script property, or '' when it is not set or is not one address.
function expectedSender() {
  return addressOf(PropertiesService.getScriptProperties().getProperty(SENDER_PROPERTY));
}

// One email to the account this script runs in.
function emailOwner(subject, lines) {
  MailApp.sendEmail(Session.getEffectiveUser().getEmail(), subject, lines.concat([
    '',
    '--',
    'XB heartbeat watch (Apps Script in this account, checks daily at about ' + RUN_HOUR + ':00 SGT).',
  ]).join('\n'));
}

// The daily check. Returns 'ok', 'missing' or 'not_set_up'.
function checkHeartbeat() {
  const now = Date.now();
  const sender = expectedSender();
  if (!sender) {
    emailOwner(SETUP_SUBJECT, [
      'The heartbeat was not checked: the script property ' + SENDER_PROPERTY + ' is missing or is not one email address.',
      'Next: in the Apps Script project "XB heartbeat watch", open Project Settings, Script Properties, and set '
        + SENDER_PROPERTY + ' to the address the ' + SUBJECT_TAG + ' emails come from.',
    ]);
    return 'not_set_up';
  }
  // Gmail search is only a coarse filter: every message is checked against the exact subject and sender below.
  const threads = GmailApp.search('subject:"XB heartbeat" newer_than:3d', 0, 50);
  let newest = 0;
  let otherSenders = 0;
  const heartbeatThreads = [];
  threads.forEach(function (thread) {
    const messages = thread.getMessages();
    const named = messages.filter(function (m) { return HEARTBEAT_RE.test(m.getSubject()); });
    const heartbeats = named.filter(function (m) { return addressOf(m.getFrom()) === sender; });
    otherSenders += named.length - heartbeats.length;
    heartbeats.forEach(function (m) { newest = Math.max(newest, m.getDate().getTime()); });
    // Only a thread made of heartbeats alone is filed away; anything else stays where it is.
    if (heartbeats.length && heartbeats.length === messages.length) heartbeatThreads.push(thread);
  });
  if (heartbeatThreads.length) {
    const label = GmailApp.getUserLabelByName(LABEL_NAME) || GmailApp.createLabel(LABEL_NAME);
    heartbeatThreads.forEach(function (thread) {
      thread.addLabel(label);
      thread.markRead();
      thread.moveToArchive();
    });
  }
  if (newest && now - newest <= MAX_AGE_HOURS * 60 * 60 * 1000) return 'ok';
  const last = newest
    ? 'The last heartbeat arrived ' + Utilities.formatDate(new Date(newest), TIME_ZONE, 'EEE d MMM yyyy, HH:mm') + ' SGT.'
    : 'No heartbeat arrived in the last 3 days.';
  const lines = ['No ' + SUBJECT_TAG + ' email came from the server PC in the last ' + MAX_AGE_HOURS + ' hours.', last];
  if (otherSenders) {
    lines.push(otherSenders + (otherSenders === 1 ? ' email' : ' emails') + ' with the heartbeat subject came from another sender and '
      + (otherSenders === 1 ? 'was' : 'were') + ' not counted. If the sending address has changed, update the script property '
      + SENDER_PROPERTY + '.');
  }
  emailOwner(ALERT_SUBJECT, lines.concat([
    '',
    'The server PC may be off or asleep, n8n may have stopped, or the XB Ops Alert Email sender may be broken.',
    'Next: forward this email to Claude.',
  ]));
  return 'missing';
}

// Run once by hand after pasting and filling in HEARTBEAT_SENDER: removes any earlier daily trigger of this
// script, then makes exactly one. Changes nothing while the setting is missing.
function installDailyTrigger() {
  if (!expectedSender()) {
    throw new Error('Set the script property ' + SENDER_PROPERTY
      + ' first (Project Settings, Script Properties): the one address the ' + SUBJECT_TAG + ' emails come from.');
  }
  ScriptApp.getProjectTriggers().forEach(function (trigger) {
    if (trigger.getHandlerFunction() === HANDLER) ScriptApp.deleteTrigger(trigger);
  });
  ScriptApp.newTrigger(HANDLER).timeBased().atHour(RUN_HOUR).everyDays(1).inTimezone(TIME_ZONE).create();
  return 'one daily trigger at about ' + RUN_HOUR + ':00 ' + TIME_ZONE;
}
