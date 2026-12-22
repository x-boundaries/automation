// XB heartbeat watch: the off-PC check of the server PC (#325 row 5, owner decision INT-AUT325-001).
//
// What it is for: n8n on the server PC sends one small email every day at 07:00 SGT, subject
// "[XB heartbeat] OK <YYYY-MM-DD>" (workflow XB Heartbeat, through XB Ops Alert Email). If the server PC is off,
// n8n has stopped or the sender is broken, nothing on the PC can say so. This script runs in the owner's own
// Google account, outside the PC, once a day at about 09:00 SGT:
//   - a heartbeat from the last 25 hours found: it files the heartbeat emails away (label "XB heartbeat",
//     archived, marked read) and sends nothing;
//   - none found: it emails the owner (this same account) one "[XB heartbeat watch] MISSING" email.
// Inputs: the mailbox only. Outputs: labels on heartbeat threads, and at most one email a day to this account.
// Who acts: the owner forwards a MISSING email to Claude. Setup: README.md in this folder (paste, run
// installDailyTrigger once, allow once). Addresses are never written here: the alert goes to the account the
// script runs in.

const SUBJECT_TAG = '[XB heartbeat]';
const HEARTBEAT_RE = /^\[XB heartbeat\] OK \d{4}-\d{2}-\d{2}$/;
const LABEL_NAME = 'XB heartbeat';
const ALERT_SUBJECT = '[XB heartbeat watch] MISSING: no heartbeat from the server PC';
// n8n sends at 07:00 and this runs at about 09:00: today's heartbeat is about 2 hours old, yesterday's 26.
const MAX_AGE_HOURS = 25;
const RUN_HOUR = 9;
const TIME_ZONE = 'Asia/Singapore';
const HANDLER = 'checkHeartbeat';

// The daily check. Returns 'ok' or 'missing' (shown in the Apps Script execution log).
function checkHeartbeat() {
  const now = Date.now();
  // Gmail search is only a coarse filter: every message is checked against the exact subject below.
  const threads = GmailApp.search('subject:"XB heartbeat" newer_than:3d', 0, 50);
  let newest = 0;
  const heartbeatThreads = [];
  threads.forEach(function (thread) {
    const messages = thread.getMessages();
    const heartbeats = messages.filter(function (m) { return HEARTBEAT_RE.test(m.getSubject()); });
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
  MailApp.sendEmail(Session.getEffectiveUser().getEmail(), ALERT_SUBJECT, [
    'No ' + SUBJECT_TAG + ' email came from the server PC in the last ' + MAX_AGE_HOURS + ' hours.',
    last,
    '',
    'The server PC may be off or asleep, n8n may have stopped, or the XB Ops Alert Email sender may be broken.',
    'Next: forward this email to Claude.',
    '',
    '--',
    'XB heartbeat watch (Apps Script in this account, checks daily at about ' + RUN_HOUR + ':00 SGT).',
  ].join('\n'));
  return 'missing';
}

// Run once by hand after pasting: removes any earlier daily trigger of this script, then makes exactly one.
function installDailyTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (trigger) {
    if (trigger.getHandlerFunction() === HANDLER) ScriptApp.deleteTrigger(trigger);
  });
  ScriptApp.newTrigger(HANDLER).timeBased().atHour(RUN_HOUR).everyDays(1).inTimezone(TIME_ZONE).create();
  return 'one daily trigger at about ' + RUN_HOUR + ':00 ' + TIME_ZONE;
}
