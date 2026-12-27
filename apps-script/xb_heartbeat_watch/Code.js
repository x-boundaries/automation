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

// One email to the account this script runs in: the plain text, and the same lines in the design of the other
// automation emails. When the design cannot be drawn, the plain text still goes out alone.
function emailOwner(subject, status, lines) {
  const foot = 'XB heartbeat watch (Apps Script in this account, checks daily at about ' + RUN_HOUR + ':00 SGT).';
  const message = [Session.getEffectiveUser().getEmail(), subject, lines.concat(['', '--', foot]).join('\n')];
  try {
    message.push({ htmlBody: xbRenderAlert({
      subject: subject,
      status: status,
      period: Utilities.formatDate(new Date(), TIME_ZONE, 'EEE d MMM yyyy, HH:mm') + ' SGT',
      brand: 'X-BOUNDARIES \u00b7 HEARTBEAT WATCH',
      banner: '',
      keep: [SENDER_PROPERTY],
      lines: lines,
      footer: [foot],
    }).html });
  } catch (error) {
    console.error('The email went out as plain text only: ' + error);
  }
  MailApp.sendEmail.apply(MailApp, message);
}

// The daily check. Returns 'ok', 'missing' or 'not_set_up'.
function checkHeartbeat() {
  const now = Date.now();
  const sender = expectedSender();
  if (!sender) {
    emailOwner(SETUP_SUBJECT, 'WARN', [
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
  emailOwner(ALERT_SUBJECT, 'FAIL', lines.concat([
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

// The design of the two emails above. Generated: never edit it here. Change the shared file it names, run the
// generator, then paste this whole file into the Apps Script project again.
// ==== BEGIN xb_email_render.js block "design" (generated: edit n8n-workflows/shared/xb_email_render.js, then run n8n-workflows/scripts/generate_email_render.py) ====
// The one look of every automation email, table first: a navy band with the status badge, one bold line, tables, the
// Next box and small print. xbRenderBrief draws a checked report with a `status`; xbRenderAlert draws an email that
// comes as plain lines. Used by both n8n senders and by the heartbeat watch script (apps-script/xb_heartbeat_watch).
// Every caller string passes through xbEsc and lands in element text only.
// Design tokens: every colour, font, size and spacing value the builders below use, in this one place. The
// builders hold no colour, font or px value of their own (tests/test_xb_email_render.py checks this).
// Colours and fonts from the private XB brand guide (Drive). Change them there first.
const XB_TOKENS = {
  colour: {
    navy: '#0f1e3d', ink: '#1c1d1d', body: '#1c1d1d', soft: '#343230', grey: '#6b6661', muted: '#6b6661',
    faint: '#6b6661', tag: '#8c867d', rule: '#e3dfd2', hair: '#e3dfd2', strong: '#8c867d', head: '#f2f2f2',
    tile: '#f6f4ee', zebra: '#f6f4ee', page: '#f6f4ee', frame: '#e3dfd2', card: '#ffffff', onNavy: '#ffffff',
    green: '#1f513f', greenBg: '#e4efe9', red: '#b3261e', redBg: '#fbe4e2', amber: '#8a5300', amberBg: '#fbf0dc',
    note: '#f6f4ee', next: '#f6f4ee', bandText: '#c9d2e3', brand: '#c9d2e3',
  },
  font: {
    family: 'Arial,Helvetica,sans-serif',
    tiny: '11px', small: '12px', base: '13px', body: '14px', lead: '15px', band: '20px',
    title: '22px', lineTitle: '1.25', lineTable: '1.35', lineList: '1.45', lineBody: '1.5',
    trackLabel: '0.4px', track: '0.5px', trackBrand: '1.5px',
  },
  size: {
    card: '960px', shareBar: '4px', hairline: '1px', accent: '2px', nextBar: '3px', tile: '200px', tileGap: '3px',
    detailColumn: '74%',
  },
  space: {
    // shared
    page: '16px 8px', banner: '10px 20px', footer: '16px 20px 18px 20px', footerRule: '10px', badge: '2px 6px',
    listIndent: '18px', nextBox: '9px 12px',
    // report
    reportHeader: '18px 22px 16px 22px', reportTitle: '6px', reportPeriod: '4px', reportHeadline: '18px 22px 4px 22px',
    kpiRow: '12px 16px 4px 16px', tile: '12px 14px', tileLine: '4px', tileNote: '5px', pill: '2px 7px',
    sectionHead: '20px 22px 6px 22px', sectionRule: '5px', sectionBody: '4px 22px 0 22px', headCell: '6px',
    cell: '8px', itemCell: '6px', itemIndent: '20px', barGap: '5px', bulletItem: '4px',
    notesRow: '18px 22px 0 22px', notesBox: '10px 12px',
    // table-first shape: a report with a `status`, or an alert
    bandHeader: '16px 20px 14px 20px', bandStatus: '8px', bandWhen: '8px', topLine: '16px 20px 4px 20px',
    briefHead: '14px 20px 0 20px', briefHeading: '0 0 6px 0', nextRow: '16px 20px 0 20px',
  },
  // How closely a table is set, loosest first: xbFit takes the first that fits the smallest phone (360px, `phone` px
  // inside the card). `word`: a longer word may break. `side`: px left and right in a cell. `font`: the text size.
  // `whole`: headings and cells of a number column stay on one line. The last one lets everything break.
  fit: {
    phone: 292,
    steps: [{ word: 24, side: 8, font: 'base', whole: true }, { word: 16, side: 8, font: 'base', whole: true },
      { word: 16, side: 4, font: 'base', whole: true }, { word: 16, side: 4, font: 'base' },
      { word: 12, side: 4, font: 'base' }, { word: 12, side: 4, font: 'small' }, { word: 12, side: 4, font: 'tiny' },
      { word: 8, side: 4, font: 'tiny' }, { word: 8, side: 2, font: 'tiny' }, { any: true, side: 2, font: 'tiny' }],
  },
  // Tone -> colour names: [badge background, badge text and border].
  tone: {
    error: ['redBg', 'red'], warn: ['amberBg', 'amber'], ok: ['greenBg', 'green'], info: ['head', 'navy'],
  },
  // Ops alert severity -> the status word of an alert without a report.
  severity: { ERROR: 'FAIL', WARN: 'WARN', INFO: 'OK' },
  // Status word -> tone: the header badge and the badge columns.
  status: { FAIL: 'error', WARN: 'warn', CHECK: 'warn', WAITING: 'warn', OK: 'ok', 'TO DO': 'info', INFO: 'info' },
};
const XB_C = XB_TOKENS.colour;
const XB_F = XB_TOKENS.font;
const XB_Z = XB_TOKENS.size;
const XB_S = XB_TOKENS.space;
const XB_FONT = 'font-family:' + XB_F.family + ';';
// Tone -> [badge background, badge text colour].
const XB_TONE = Object.fromEntries(Object.entries(XB_TOKENS.tone).map(([tone, names]) => [tone, names.map((n) => XB_C[n])]));
const XB_STATUS = XB_TOKENS.status;
const XB_CELL_TONE = { none: '', pos: XB_C.green, neg: XB_C.red, muted: XB_C.muted, warn: XB_C.amber };
// Row style -> [row background, space above and below a cell, cell style shared by every cell, first-cell extra style].
const XB_ROW = {
  none: ['', XB_S.cell, 'border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.rule + ';', 'font-weight:bold;'],
  item: ['', XB_S.itemCell, 'border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.hair + ';', 'padding-left:' + XB_S.itemIndent + ';'],
  muted: ['', XB_S.cell, 'color:' + XB_C.grey + ';', 'font-size:' + XB_F.small + ';'],
  total: [XB_C.tile, XB_S.cell, 'border-top:' + XB_Z.accent + ' solid ' + XB_C.navy + ';font-weight:bold;', ''],
  band_red: [XB_C.redBg, XB_S.cell, 'color:' + XB_C.red + ';font-weight:bold;', ''],
  band_amber: [XB_C.amberBg, XB_S.cell, 'color:' + XB_C.amber + ';font-weight:bold;', ''],
  band_navy: [XB_C.tile, XB_S.cell, 'color:' + XB_C.navy + ';font-weight:bold;', ''],
};

function xbEsc(value) {
  return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function xbPick(table, key, fallback) {
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : table[fallback];
}

// Text that a line break must not split (a date, a time, an amount, a bill number), or that must be allowed to split
// because it is longer than a phone column (a link, a file path). Everything else wraps at its spaces.
const XB_SPLIT = 'overflow-wrap:anywhere;word-break:break-word';
const XB_WHOLE = 'overflow-wrap:normal;word-break:normal';
const XB_LOOSE = XB_TOKENS.fit.steps[0];
const XB_FIGURES = [
  '(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) )?\\b\\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*(?: \\d{4})?\\b',
  '\\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \\d{4}\\b', '\\b\\d{1,2}:\\d{2}(?::\\d{2})? SGT\\b',
  '-?(?:\\b(?:SGD|USD|JPY|EUR)|S\\$|\\$) ?-?\\d[\\d,]*(?:\\.\\d+)?',
  '(?<![\\w./:-])(?=[A-Za-z/-]*\\d)[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)+(?![\\w/-]|\\.\\w)'];
// False only while a report over the size limit is drawn again: the figures then have no markup of their own.
let xbKeepFigures = true;
// The runs of a text that need markup. Group 1 or 2: a word that may break. No group: a figure that may not. A bill
// number of up to 16 characters is a figure at every step; a longer code breaks like any long word.
const XB_RUNS = {};
function xbRuns(step) {
  const key = step.word + (xbKeepFigures ? ' figures' : '');
  if (!XB_RUNS[key]) {
    XB_RUNS[key] = new RegExp(['(\\S{' + (Math.max(step.word, 16) + 1) + ',})', ...(xbKeepFigures ? XB_FIGURES : []),
      '([A-Za-z_]{' + (step.word + 1) + ',})'].join('|'), 'g');
  }
  return XB_RUNS[key];
}
function xbText(value, step = XB_LOOSE) {
  if (step.any) return xbEsc(value);
  const text = String(value);
  let html = '';
  let from = 0;
  for (const m of text.matchAll(xbRuns(step))) {
    html += xbEsc(text.slice(from, m.index)) + '<span style="' + (m[1] || m[2] ? XB_SPLIT : 'white-space:nowrap') + '">' + xbEsc(m[0]) + '</span>';
    from = m.index + m[0].length;
  }
  return html + xbEsc(text.slice(from));
}

// How wide a text is for a font size of 1, in the font of the emails: a class of characters counts as its widest member, or nearly.
const XB_WIDTHS = [[/[ijl]/, 0.23], [/[ \u00a0.,:;!/\\[\]|tfI]/, 0.28], [/[-()r'"`{}*]/, 0.36], [/[ckszxyvJ]/, 0.5],
  [/[mMWw%@]/, 0.9], [/[CDGHNOQRU]/, 0.76], [/[A-Z&]/, 0.67]];
function xbWidth(text) {
  return [...String(text)].reduce((sum, c) => sum + (XB_WIDTHS.find(([re]) => re.test(c)) || [0, 0.57])[1], 0);
}

// The widest part of a text that stays on one line at this step.
function xbWidest(text, step) {
  const parts = String(text).replace(xbRuns(step), (run, ...groups) => (groups[0] || groups[1] ? ' ' : run.replace(/ /g, '\u00a0')));
  return Math.max(0, ...parts.split(' ').map(xbWidth));
}

// The step a table is set at: the loosest one whose columns fit a phone beside each other.
function xbFit(section) {
  const { phone, steps } = XB_TOKENS.fit;
  const px = (size) => parseFloat(XB_F[size]);
  const bold = 1.08;
  const width = (step) => section.columns.reduce((sum, c, i) => {
    const number = i > 0 && c.align === 'right' && step.whole;
    const oneLine = step.whole && (c.badge || c.align === 'right');
    let need = (oneLine ? xbWidth(c.label) : xbWidest(c.label, step)) * px(step.font === 'base' ? 'small' : step.font) * bold;
    for (const row of section.rows) {
      const strong = i === 0 || ['total', 'band_red', 'band_amber', 'band_navy'].includes(row.style) ? bold : 1;
      const indent = i === 0 && row.style === 'item' ? parseFloat(XB_S.itemIndent) - step.side : 0;
      for (const cell of [].concat(row.cells[i])) {
        // A badge has padding, a border and spaced letters of its own.
        need = Math.max(need, indent + (c.badge ? xbWidth(cell) * px('tiny') * bold + String(cell).length * px('track') + 14
          : (number ? xbWidth(cell) : xbWidest(cell, step)) * px(step.font) * strong));
      }
      if (i === 0) {
        need = Math.max(need, indent + xbWidest(row.tag || '', step) * px('tiny'), indent + xbWidest(row.sub || '', step) * px('small'));
      }
    }
    return sum + need + 2 * step.side;
  }, 0);
  return steps.find((step) => step.any || width(step) <= phone);
}

// The outer frame: a light page, one card that grows to XB_Z.card and fills a smaller screen, rows of content.
function xbFrame(title, rows) {
  return '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width,initial-scale=1"><title>' + xbEsc(title) + '</title></head>'
    + '<body style="margin:0;padding:' + XB_S.page + ';background:' + XB_C.page + ';' + XB_FONT + 'color:' + XB_C.body + '">'
    + '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:' + XB_Z.card + ';'
    + 'margin:0 auto;background:' + XB_C.card + ';border:' + XB_Z.hairline + ' solid ' + XB_C.frame + ';border-collapse:collapse;' + XB_SPLIT + '">'
    + rows.join('') + '</table></body></html>';
}

function xbRow(style, inner) {
  return '<tr><td style="' + style + '">' + inner + '</td></tr>';
}

function xbBanner(text) {
  return xbRow('padding:' + XB_S.banner + ';background:' + XB_C.amberBg + ';color:' + XB_C.amber + ';font-size:' + XB_F.base
    + ';font-weight:bold', xbText(text));
}

// The small print. Its dates and amounts stay on one line too, but the last line is plain: the inbox check reads it.
function xbFooter(lines) {
  return xbRow('padding:' + XB_S.footer, '<div style="border-top:' + XB_Z.hairline + ' solid ' + XB_C.rule + ';padding-top:'
    + XB_S.footerRule + ';font-size:' + XB_F.tiny + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.faint
    + '">' + lines.map((line, i) => (i < lines.length - 1 ? xbText(line) : xbEsc(line))).join('<br>') + '</div>');
}

// A square status badge: the header band and the badge columns.
function xbBadge(word, tone) {
  const t = xbPick(XB_TONE, tone, 'info');
  return '<span style="display:inline-block;background:' + t[0] + ';color:' + t[1] + ';font-size:' + XB_F.tiny + ';font-weight:bold;'
    + 'letter-spacing:' + XB_F.track + ';padding:' + XB_S.badge + ';border:' + XB_Z.hairline + ' solid ' + t[1] + '">'
    + xbEsc(word) + '</span>';
}

// "6 Dec 2026 14:05 SGT" for an epoch time in ms (Singapore has no daylight saving time).
function xbSgtStamp(ms) {
  if (typeof ms !== 'number' || !Number.isFinite(ms)) throw new Error('bad time');
  const d = new Date(ms + 8 * 60 * 60 * 1000);
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const two = (n) => String(n).padStart(2, '0');
  return d.getUTCDate() + ' ' + months[d.getUTCMonth()] + ' ' + d.getUTCFullYear() + ' ' + two(d.getUTCHours()) + ':'
    + two(d.getUTCMinutes()) + ' SGT';
}

function xbKpiTile(kpi) {
  const toneColour = xbPick(XB_CELL_TONE, kpi.tone, 'none');
  const pill = { pos: [XB_C.greenBg, XB_C.green], neg: [XB_C.redBg, XB_C.red], none: [XB_C.rule, XB_C.grey] };
  const p = xbPick(pill, kpi.tone, 'none');
  const hasDelta = typeof kpi.delta === 'string' && kpi.delta !== '';
  let html = '<div style="font-size:' + XB_F.tiny + ';color:' + XB_C.grey + ';font-weight:bold;letter-spacing:' + XB_F.trackLabel
    + '">' + xbEsc(String(kpi.label).toUpperCase()) + '</div>'
    + '<div style="font-size:' + XB_F.title + ';font-weight:bold;color:' + (hasDelta || !toneColour ? XB_C.ink : toneColour)
    + ';padding-top:' + XB_S.tileLine + '">' + xbText(kpi.value) + '</div>';
  if (hasDelta) {
    html += '<div style="padding-top:' + XB_S.tileLine + '"><span style="display:inline-block;background:' + p[0] + ';color:' + p[1]
      + ';font-size:' + XB_F.small + ';font-weight:bold;padding:' + XB_S.pill + '">' + xbText(kpi.delta) + '</span></div>';
  }
  if (typeof kpi.note === 'string' && kpi.note !== '') {
    html += '<div style="font-size:' + XB_F.small + ';color:' + XB_C.grey + ';padding-top:' + XB_S.tileNote + '">'
      + xbText(kpi.note) + '</div>';
  }
  return '<div style="display:inline-block;vertical-align:top;box-sizing:border-box;min-width:' + XB_Z.tile + ';flex:1 1 '
    + XB_Z.tile + ';margin:' + XB_Z.tileGap + ';background:' + XB_C.tile + ';border:' + XB_Z.hairline + ' solid ' + XB_C.frame
    + ';padding:' + XB_S.tile + '">' + html + '</div>';
}

// The figure tiles: up to four beside each other on a computer, one under the other on a phone. A mail app that does
// not know flex shows them as plain blocks.
function xbKpiRow(kpis) {
  return xbRow('padding:' + XB_S.kpiRow, '<div style="display:flex;flex-wrap:wrap">' + kpis.map(xbKpiTile).join('') + '</div>');
}

// Wrap rule: number columns (right-aligned) and badge columns stay on one line and text columns wrap. A table that is
// too wide for a phone that way is set closer (xbFit), on every screen: an email cannot ask how wide the screen is.
function xbTableSection(section) {
  const columns = section.columns;
  const step = xbFit(section);
  const pad = (space) => 'padding:' + space + ' ' + step.side + 'px;';
  const oneLine = (c) => !!c && (c.badge === true || (c.align === 'right' && step.whole === true));
  const head = '<tr>' + columns.map((c) => '<td' + (c.align === 'right' ? ' align="right"' : '') + ' style="background:'
    + XB_C.head + ';color:' + XB_C.soft + ';' + pad(XB_S.headCell) + 'font-size:' + XB_F[step.font === 'base' ? 'small' : step.font] + ';font-weight:bold;'
    + 'border-bottom:' + XB_Z.hairline + ' solid ' + XB_C.strong + (oneLine(c) && step.whole ? ';white-space:nowrap' : '')
    + (c.wide ? ';width:' + XB_Z.detailColumn : '') + '">'
    + (oneLine(c) && step.whole ? xbEsc(c.label) : xbText(c.label, step)) + '</td>').join('') + '</tr>';
  let plain = 0;
  const body = section.rows.map((row) => {
    const styleName = typeof row.style === 'string' ? row.style : 'none';
    const style = xbPick(XB_ROW, styleName, 'none');
    let background = style[0];
    if (styleName === 'none') {
      if (plain % 2 === 1) background = XB_C.zebra;
      plain += 1;
    }
    const tones = Array.isArray(row.tones) ? row.tones : [];
    const cells = row.cells.map((cell, i) => {
      const colour = xbPick(XB_CELL_TONE, tones[i], 'none');
      const right = columns[i] && columns[i].align === 'right';
      const badge = columns[i] && columns[i].badge === true;
      const fixed = i > 0 && oneLine(columns[i]);
      // An alert's detail cell is a list: one line of the email each.
      let inner = badge && cell !== '' ? xbBadge(cell, xbPick(XB_STATUS, cell, 'INFO'))
        : [].concat(cell).map((line) => (fixed ? xbEsc(line) : xbText(line, step))).join('<br>');
      if (i === 0) {
        if (typeof row.tag === 'string' && row.tag !== '') {
          inner += ' <span style="color:' + XB_C.tag + ';font-size:' + XB_F.tiny + ';font-weight:normal">' + xbText(row.tag, step) + '</span>';
        }
        if (typeof row.sub === 'string' && row.sub !== '') {
          inner += '<br><span style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';font-weight:normal">' + xbText(row.sub, step)
            + '</span>';
        }
        if (Number.isInteger(row.bar) && row.bar >= 0 && row.bar <= 100) {
          inner += '<div style="background:' + XB_C.rule + ';height:' + XB_Z.shareBar + ';margin-top:' + XB_S.barGap
            + ';width:100%"><div style="background:' + XB_C.navy + ';height:' + XB_Z.shareBar + ';width:' + row.bar + '%"></div></div>';
        }
      }
      return '<td' + (right ? ' align="right"' : '') + ' style="' + pad(style[1]) + style[2] + (i === 0 ? style[3] : '')
        + (fixed ? 'white-space:nowrap;' : '') + (colour ? 'color:' + colour + ';' : '') + '">' + inner
        + '</td>';
    }).join('');
    return '<tr valign="top"' + (background ? ' style="background:' + background + '"' : '') + '>' + cells + '</tr>';
  }).join('');
  return '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;'
    + (step.any ? XB_SPLIT : XB_WHOLE) + ';font-size:' + XB_F[step.font] + ';line-height:' + XB_F.lineTable + '">' + head + body + '</table>';
}

function xbBulletSection(section) {
  return '<ul style="margin:0;padding-left:' + XB_S.listIndent + ';font-size:' + XB_F.base + ';line-height:' + XB_F.lineList + '">'
    + section.rows.map((row) => {
      const colour = xbPick(XB_CELL_TONE, Array.isArray(row.tones) ? row.tones[0] : 'none', 'none');
      let inner = xbText(row.cells[0]);
      if (typeof row.sub === 'string' && row.sub !== '') {
        inner += '<br><span style="font-size:' + XB_F.small + ';color:' + XB_C.muted + '">' + xbText(row.sub) + '</span>';
      }
      return '<li style="padding-bottom:' + XB_S.bulletItem + (colour ? ';color:' + colour : '') + '">' + inner + '</li>';
    }).join('') + '</ul>';
}

// The text part of a table-first report: title, status and period, top line, figures, one "a | b | c" line per
// table row under its column labels, Next, then the notes and the footer as small print.
function xbBriefText(report, ctx) {
  const out = [];
  if (ctx.banner) out.push(ctx.banner, '');
  out.push(String(report.title).toUpperCase(), report.status + (report.period ? ' | ' + report.period : ''), '',
    report.headline);
  if (report.kpis.length) {
    out.push('');
    for (const kpi of report.kpis) {
      const extra = [kpi.delta, kpi.note].filter((v) => typeof v === 'string' && v !== '');
      out.push('  ' + kpi.label + ': ' + kpi.value + (extra.length ? ' (' + extra.join('; ') + ')' : ''));
    }
  }
  for (const section of report.sections) {
    out.push('');
    if (section.heading.trim() !== '') out.push(String(section.heading).toUpperCase());
    if (section.intro) out.push(section.intro);
    if (section.kind === 'table') out.push(section.columns.map((c) => c.label).join(' | '));
    for (const row of section.rows) {
      out.push('- ' + row.cells[0] + (row.tag ? ' [' + row.tag + ']' : '')
        + (row.cells.length > 1 ? ' | ' + row.cells.slice(1).join(' | ') : ''));
      if (row.sub) out.push('    ' + row.sub);
    }
  }
  if (report.next) out.push('', 'Next: ' + report.next);
  out.push('', '--', ...report.notes, ...ctx.footer);
  return out.join('\n');
}

// The "Next:" box, shared by both report shapes.
function xbNextRow(text) {
  return xbRow('padding:' + XB_S.nextRow, '<div style="background:' + XB_C.next + ';border-left:' + XB_Z.nextBar + ' solid '
    + XB_C.navy + ';padding:' + XB_S.nextBox + ';font-size:' + XB_F.body + ';color:' + XB_C.body + '"><strong>Next:</strong> '
    + xbText(text) + '</div>');
}

// A table-first report (with a `status`): navy band with the wordmark line, title, status badge and period; the
// top line; figure tiles; tables under plain headings (a blank heading shows none); the Next box; the notes as
// small print above the footer lines. ctx: { brand, banner, footer: [lines], pageTitle (default: the title) }.
// Returns { html, text }.
function xbRenderBrief(report, ctx) {
  const rows = [];
  if (ctx.banner) rows.push(xbBanner(ctx.banner));
  rows.push(xbRow('background:' + XB_C.navy + ';padding:' + XB_S.bandHeader,
    '<div style="font-size:' + XB_F.tiny + ';letter-spacing:' + XB_F.trackBrand + ';color:' + XB_C.brand + ';font-weight:bold">'
    + xbEsc(ctx.brand) + '</div>'
    + '<div style="font-size:' + XB_F.band + ';font-weight:bold;color:' + XB_C.onNavy + ';padding-top:' + XB_S.reportTitle
    + ';line-height:' + XB_F.lineTitle + '">' + xbText(report.title) + '</div>'
    + '<div style="padding-top:' + XB_S.bandStatus + '">' + xbBadge(report.status, xbPick(XB_STATUS, report.status, 'INFO'))
    + (report.period ? '<span style="font-size:' + XB_F.small + ';color:' + XB_C.bandText + ';padding-left:' + XB_S.bandWhen
      + '">' + xbText(report.period) + '</span>' : '') + '</div>'));
  rows.push(xbRow('padding:' + XB_S.topLine + ';font-size:' + XB_F.lead + ';line-height:' + XB_F.lineBody + ';color:' + XB_C.ink,
    '<strong>' + xbText(report.headline) + '</strong>'));
  if (report.kpis.length) rows.push(xbKpiRow(report.kpis));
  for (const section of report.sections) {
    const heading = section.heading.trim() === '' ? '' : '<div style="font-size:' + XB_F.base + ';font-weight:bold;color:'
      + XB_C.soft + ';padding:' + XB_S.briefHeading + '">' + xbText(section.heading) + '</div>';
    const intro = section.intro ? '<div style="font-size:' + XB_F.small + ';color:' + XB_C.muted + ';padding:'
      + XB_S.briefHeading + '">' + xbText(section.intro) + '</div>' : '';
    rows.push(xbRow('padding:' + XB_S.briefHead, heading + intro
      + (section.kind === 'bullets' ? xbBulletSection(section) : xbTableSection(section))));
  }
  if (report.next) rows.push(xbNextRow(report.next));
  rows.push(xbFooter([...report.notes, ...ctx.footer]));
  return { html: xbFrame(ctx.pageTitle || report.title, rows), text: xbBriefText(report, ctx) };
}

// ---- an email that comes as plain lines ---- //

// Codes stay in the small print and the reader gets words: NO_PDF_LINK reads "no PDF link". A code is one word made of
// letters and underscores in one case; file names, links, labels, bill numbers and dates never match.
const XB_CODE_RE = /^(?=[^_]*_)(?:[A-Z][A-Z0-9]*(?:[_:][A-Z][A-Z0-9]*)+|[a-z][a-z0-9]*(?:[_:][a-z][a-z0-9]*)+)$/;
const XB_CAPITALS = ['AC2', 'AI', 'AP', 'AR', 'GST', 'ID', 'PDF', 'PI', 'SIMBA', 'SQL', 'URL', 'VM', 'XT'];
const XB_MAX_CODES = 8;
const xbCodeWords = (code) => code.replace(/^(SB|TC)_/, '').toLowerCase().replace(/:/g, ': ').replace(/_/g, ' ')
  .replace(/[a-z0-9]+/g, (word) => (XB_CAPITALS.includes(word.toUpperCase()) ? word.toUpperCase() : word));
// A sentence starts with a capital; a name such as n8n or icebreaker, a path or a link stays as it is.
const xbStart = (text) => (/^(?!icebreaker\b)[a-z]+(?![\w./:-])/.test(text) ? text.charAt(0).toUpperCase() + text.slice(1) : text);

// The parts of the plain lines: { headline, rows: [{ what, detail: [lines] }], next, small: [texts], codes }.
// Line shapes: "CODE: help" (the lines right after it belong to it), "Label: value", "Why:" (names what follows),
// "- item", "Next: x", a runbook or run id (small print), and any other sentence (a "Details" row). A blank line ends a
// row. A long line without an end mark goes on in the next one: callers wrap their sentences. Not so after a folder path
// or a number that ends the line ("with these names: 2027/Bills"): that is a value to copy, and the next line is its own.
function xbAlertParts(opts) {
  const codes = [];
  const words = (text) => xbStart(text.split(' ').map((word) => {
    const [, open, core, close] = /^([("'[]*)(.*?)([)\]"',.;:]*)$/.exec(word);
    if (opts.system && core === opts.system) return open + opts.name + close;
    if ((opts.keep || []).includes(core)) return word;
    const pair = /^([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*)=(.*)$/.exec(core);
    if (pair) return open + pair[1].replace(/_/g, ' ') + '=' + pair[2] + close;
    if (!XB_CODE_RE.test(core)) return word;
    if (!codes.includes(core)) codes.push(core);
    return open + xbCodeWords(core) + close;
  }).join(' '));
  const CODE_LINE = /^([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?: \([^)]*\))?): (.*\S.*)$/;
  const LABEL = /^([A-Z](?:[^:.]|\.(?! )){0,59}): (.*\S.*)$/;
  const labelOf = (text, most = 5) => {
    const m = LABEL.exec(text);
    return m && m[1].replace(/\([^)]*\)/g, ' ').trim().split(/ +/).length <= most ? m : null;
  };
  const isBullet = (line) => /^ *- +\S/.test(line);
  const endsOnValue = (line) => /: (?:[^:]*\/[^:]*|[^:]*\d[^\s:]*)$/.test((CODE_LINE.exec(line) || labelOf(line) || ['', '', line])[2]);
  const lines = [];
  for (const line of opts.lines.map(String)) {
    const last = lines.length ? lines[lines.length - 1] : '';
    const text = line.trim();
    const goesOn = last.length >= 60 && !/[.:!?)]$/.test(last) && !CODE_LINE.test(text) && !labelOf(text) && !/:$/.test(text)
      && !(/^[A-Z]/.test(text) && endsOnValue(last));
    if (text && last && !isBullet(line) && (goesOn || (/^ /.test(line) && !/:$/.test(last)))) lines[lines.length - 1] = last + ' ' + text;
    else lines.push(isBullet(line) ? line.replace(/^( *)- +/, '$1- ').trimEnd() : text);
  }
  const out = { headline: opts.headline || '', rows: [], next: '', small: [], codes };
  let open = null; // the row the next plain line belongs to
  const row = (what, detail, kind) => {
    open = { what, detail: detail === '' ? [] : [detail], kind };
    out.rows.push(open);
  };
  const plain = (text) => {
    if (open === null) row('Details', words(text), 'details');
    else if (open.kind === 'next') out.next += ' ' + words(text);
    else open.detail.push(words(text));
  };
  const one = (text, alone) => {
    const code = CODE_LINE.exec(text);
    // Under a code line only a short label starts a row: "Do nothing at first: x" is still its help.
    const label = code ? null : labelOf(text, open && open.kind === 'code' ? 3 : 5);
    if (code) {
      row(words(code[1]), words(code[2]), 'code');
    } else if (label && /^Next( step)?$/.test(label[1])) {
      out.next = (out.next ? out.next + ' ' : '') + words(label[2]);
      open = { kind: 'next' };
    } else if (label && /^(Code|Execution)$/.test(label[1])) {
      out.small.push(text);
    } else if (label && /^(What to do|More|Help|Runbook)$/.test(label[1]) && /^docs\/\S+\.md/.test(label[2])) {
      out.small.push('Runbook: ' + label[2].replace(/\.$/, ''));
    } else if (label) {
      // A short value loses its full stop: a bill number is copied as it is.
      row(words(label[1]), words(label[2].replace(/^([^.]{1,40})\.$/, '$1')), 'label');
    } else if (/[^:]:$/.test(text)) {
      row(words(text.slice(0, -1)), '', 'heading');
    } else {
      if (open && (open.kind === 'label' || open.listed || (open.kind === 'code' && !alone))) open = null;
      plain(text);
    }
  };
  // "Nothing was changed. What to do: x" is two parts.
  const split = (text) => text.split(/(?<=\.) (?=[A-Z][a-z]+(?: [a-z]+){0,2}: \S)/);
  for (const line of lines) {
    if (line === '') {
      open = null;
    } else if (out.headline === '') {
      const [first, ...rest] = split(line.replace(/^ *- /, ''));
      out.headline = words(first);
      rest.forEach((part) => one(part, false));
    } else if (isBullet(line)) {
      const text = line.replace(/^ *- /, '');
      const label = labelOf(text);
      if (label && !(open && open.kind === 'heading')) row(words(label[1]), words(label[2]), 'label');
      else plain(text);
      open.listed = true; // the sentence after a list is not part of it
    } else {
      const parts = split(line);
      parts.forEach((part) => one(part, parts.length === 1));
    }
  }
  return out;
}

// opts: { subject, status, period, brand, banner, lines, footer: [lines], next, headline, system, keep }. HTML only: the
// sender's text part stays the lines as they came. The title is the subject without its bracket. `headline` is given
// when the lines have none of their own, else it is the first line. `next` shows when the lines have no "Next:". `system`
// is a system code to show by its name (the one in the subject's bracket); `keep` lists words that must be typed exactly.
// Returns { html }.
function xbRenderAlert(opts) {
  const m = /^\[ (.+?) \] (.+)$/.exec(opts.subject);
  const parts = xbAlertParts({ ...opts, name: m ? m[1].replace(/ Test$/, '') : opts.system });
  const extra = parts.codes.length - XB_MAX_CODES;
  const small = (parts.codes.length ? ['Codes: ' + parts.codes.slice(0, XB_MAX_CODES).join(', ')
    + (extra > 0 ? ' and ' + extra + ' more in the plain text of this email' : '')] : []).concat(parts.small);
  const next = xbStart(parts.next || opts.next || '');
  return { html: xbRenderBrief({
    title: m ? m[1] + ': ' + m[2] : opts.subject,
    status: opts.status,
    period: opts.period,
    headline: parts.headline,
    kpis: [],
    sections: parts.rows.length === 0 ? [] : [{ heading: '', kind: 'table',
      columns: [{ label: 'What', align: 'left' }, { label: 'Detail', align: 'left', wide: true }],
      rows: parts.rows.map((r) => ({ cells: [r.what, r.detail] })) }],
    next,
    notes: small.length ? [small.join(' | ')] : [],
  }, { brand: opts.brand, banner: opts.banner, footer: opts.footer, pageTitle: opts.subject }).html };
}
// ==== END xb_email_render.js block "design" ====
