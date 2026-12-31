// Shared code of the website checks (docs/website_checks.md). Source of truth: the Code steps named in
// n8n-workflows/scripts/generate_website_checks_code.py hold a copy of the blocks below; edit here, then run that script.
// n8n's Code steps have no URL, fetch, process or crypto, so nothing here may use them.

// ==== BEGIN xb_website_checks.js block "answer" (generated: edit n8n-workflows/shared/xb_website_checks.js, then run n8n-workflows/scripts/generate_website_checks_code.py) ====
// What one answer of Shopify is worth: '' when it can be used, else the code of a check that did not run. An answer with
// an error inside is never usable, also when it has data: the data can be a part of the truth.
//   shop_refused    the key may not read this (a missing right, an approval that was taken back)
//   shop_busy       too many requests at once
//   shop_error      any other error Shopify names
//   search_ignored  Shopify did not understand the search and answered with everything
//   no_answer       nothing usable came back, or the step handed on something else
function xbShopProblem(answer) {
  if (answer === null || typeof answer !== 'object') return 'no_answer';
  if (answer.error !== undefined) {
    const given = answer.error !== null && typeof answer.error === 'object'
      ? [answer.error.httpCode, answer.error.status, answer.error.statusCode, answer.error.message] : [answer.error];
    const status = given.map((one) => /^\D{0,40}status code (\d{3})\b|^(\d{3})(?: - |$)/.exec(String(one))).find(Boolean);
    if (!status) return 'no_answer';
    const number = status[1] || status[2];
    if (number === '401' || number === '403') return 'shop_refused';
    return number === '429' ? 'shop_busy' : 'shop_error';
  }
  const errors = [].concat(answer.errors === undefined || answer.errors === null ? [] : answer.errors);
  if (errors.length) {
    const says = (codes, words) => errors.some((one) => codes.includes(one && one.extensions && one.extensions.code)
      || words.test(typeof one === 'string' ? one : String(one && one.message)));
    if (says(['THROTTLED'], /throttled|exceeded \d+ calls/i)) return 'shop_busy';
    return says(['ACCESS_DENIED'], /not approved|access denied|requires merchant approval|invalid api key/i) ? 'shop_refused' : 'shop_error';
  }
  const searches = answer.extensions && Array.isArray(answer.extensions.search) ? answer.extensions.search : [];
  if (searches.some((one) => one && Array.isArray(one.warnings) && one.warnings.length)) return 'search_ignored';
  return answer.data !== null && typeof answer.data === 'object' ? '' : 'no_answer';
}
// Whether the answer to a sign-in holds no usable access token.
const xbSignInFailed = (answer) => !answer || answer.error !== undefined || typeof answer.access_token !== 'string' || answer.access_token.length < 10;
// ==== END xb_website_checks.js block "answer" ====

// ==== BEGIN xb_website_checks.js block "text" (generated: edit n8n-workflows/shared/xb_website_checks.js, then run n8n-workflows/scripts/generate_website_checks_code.py) ====
// Text of the shop made fit for an email of XB Ops Alert Email, which takes plain ASCII only and refuses an alert that
// holds the name of another alert system. An item called "HEALTH Bar" must not stop its email, so such a name is
// written "Health". XB_ALERT_SYSTEMS is the sender's own list; a test keeps the two equal.
const XB_ALERT_SYSTEMS = ['AC2-STOCK', 'AC2-ARAP', 'ENERGYGRID', 'MEMBER-SYNC', 'HEALTH', 'KIT-RETAG', 'MEMBER-POS', 'XT-CODES', 'AC2-SALES', 'XT-TILL', 'TC-NOTICE', 'CONSIGN-INV', 'SIMBA-INV', 'COURIER', 'NET-SALES', 'WEBSITE', 'ITEM-IMPORT', 'AUTO-SYNC'];
function xbShopText(value, max, blank) {
  let text = String(value === null || value === undefined ? '' : value).normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
    .replace(/[\u2018\u2019]/g, "'").replace(/[\u201c\u201d]/g, '"').replace(/[\u2010-\u2015]/g, '-').replace(/\u00d7/g, 'x')
    .replace(/[^\x20-\x7e]/g, ' ').replace(/ +/g, ' ').trim();
  for (const name of XB_ALERT_SYSTEMS) text = text.split(name).join(name.charAt(0) + name.slice(1).toLowerCase());
  if (text.length > max) text = text.slice(0, max).trim() + '...';
  return text || blank;
}
// ==== END xb_website_checks.js block "text" ====

// ==== BEGIN xb_website_checks.js block "orders" (generated: edit n8n-workflows/shared/xb_website_checks.js, then run n8n-workflows/scripts/generate_website_checks_code.py) ====
// The orders of one search, from all its pages: { problem, orders }, each order once. `fits` says for an order whether the
// search really was about it; one that does not fit means that Shopify ignored the search (search_ignored), which it can do
// without a word. The counter-check: the same request asks for any order of the last 14 days as `recent`. The shop sells every
// week, so none at all means that the answer is wrong (no_orders_14_days), not that there is nothing to report.
const XB_ORDER_ID = /^gid:\/\/shopify\/Order\/(\d+)$/;
function xbOrderList(pages, fields, fits) {
  const stop = (problem) => ({ problem, orders: [] });
  const problem = pages.map(xbShopProblem).find(Boolean);
  if (problem) return stop(problem);
  const lists = pages.map((page) => page.data.orders);
  if (!lists.length || !lists.every((one) => one && Array.isArray(one.nodes) && one.pageInfo) || lists.at(-1).pageInfo.hasNextPage !== false) return stop('answer_cut');
  const recent = pages[0].data.recent;
  if (!recent || !Array.isArray(recent.nodes)) return stop('answer_cut');
  if (!recent.nodes.length) return stop('no_orders_14_days');
  const orders = [...new Map(lists.flatMap((one) => one.nodes).map((order) => [order && order.id, order])).values()];
  if (!orders.every((order) => order && XB_ORDER_ID.test(order.id) && typeof order.name === 'string' && fields.every((field) => field in order))) return stop('answer_cut');
  return orders.every(fits) ? { problem: '', orders } : stop('search_ignored');
}
// ==== END xb_website_checks.js block "orders" ====

// ==== BEGIN xb_website_checks.js block "email" (generated: edit n8n-workflows/shared/xb_website_checks.js, then run n8n-workflows/scripts/generate_website_checks_code.py) ====
// One email of a website check for XB Ops Alert Email: { severity, key, short, report, lines }. `rows` are xbBrief's rows; the
// table holds 25 and the text 4,000 characters, the Next line included, so a long list ends with "And n more" and never
// makes the sender refuse the email every hour. `see` says where the rest can be seen. Needs xbBrief.
const XB_MAX_ROWS = 24;
const XB_MAX_LINES_TEXT = 3600;
const XB_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
// "28 Dec 2026", the day in Singapore of a time.
const xbDay = (iso) => { const at = new Date(Date.parse(iso) + 8 * 3600000); return at.getUTCDate() + ' ' + XB_MONTHS[at.getUTCMonth()] + ' ' + at.getUTCFullYear(); };
function xbCheckEmail({ title, status, topline, columns, rows, see, next, small, key, short }) {
  const more = (left) => ({ what: 'And ' + left + ' more', status: '', action: see });
  const lineOf = (row) => '- ' + [row.what, row.status, row.count === undefined ? '-' : row.count, row.action].join(' | ');
  const report = xbBrief({ title, status, when: '', topline, columns, next, small: ['Runbook: docs/website_checks.md', ...(small ? [small] : [])],
    rows: rows.length > XB_MAX_ROWS ? [...rows.slice(0, XB_MAX_ROWS), more(rows.length - XB_MAX_ROWS)] : rows });
  const all = rows.slice(0, XB_MAX_ROWS).map(lineOf);
  let fits = 0;
  for (let size = 0; fits < all.length && (size += all[fits].length + 1) <= XB_MAX_LINES_TEXT; fits += 1);
  const lines = [...all.slice(0, fits), ...(fits < rows.length ? [lineOf(more(rows.length - fits))] : []), 'Next: ' + next];
  return { severity: status === 'INFO' ? 'INFO' : 'WARN', key, short, report, lines };
}
// ==== END xb_website_checks.js block "email" ====

// ==== BEGIN xb_website_checks.js block "not-run" (generated: edit n8n-workflows/shared/xb_website_checks.js, then run n8n-workflows/scripts/generate_website_checks_code.py) ====
// The one email a day about checks that did not run, built without a Code step, so that it also leaves when n8n can run none.
// `checks`: one { name, row, code, waiting } per check; `waiting` names the orders and emails that it did not finish.
// n8n ends an expression at two closing braces side by side, so none may stand here.
const XB_NOT_RUN_WORDS = {
  could_not_sign_in: 'The sign-in to Shopify failed',
  shop_refused: 'Shopify refused: a right or an approval of the app is missing',
  shop_busy: 'Shopify was too busy',
  shop_error: 'Shopify answered with an error',
  no_answer: 'Shopify gave no usable answer',
  answer_cut: 'A part of the answer was missing',
  search_ignored: 'Shopify ignored the search',
  no_orders_14_days: 'Shopify showed no order at all for 14 days, which cannot be right',
  order_not_read: 'An order could not be read',
  query_refused: 'Shopify did not understand the question about visitors',
  no_visitors: 'Shopify showed a whole day without a visitor, which cannot be right',
  list_not_read: 'The list of orders in n8n could not be read',
  told_not_read: 'The log of sent emails in n8n could not be read',
  list_not_saved: 'An order could not be written on the list in n8n',
  email_not_sent: 'An email did not leave',
  step_not_run: 'n8n could not run a step',
  no_internet: 'This computer had no internet',
  check_blocked: 'The website turned our check away, which says nothing about visitors',
  runs_not_read: 'The list of earlier looks in n8n could not be read',
  row_not_saved: 'What this look saw could not be written in n8n',
};
const xbNotRunAlert = (title, what, checks) => {
  const next = 'Forward this email to Claude.';
  const waiting = checks.flatMap((check) => check.waiting);
  const rows = [...checks.map((check) => [check.row, 'WARN', '-', XB_NOT_RUN_WORDS[check.code] + ' (' + check.code + ')']),
    ...waiting.slice(0, 10).map((one) => [one, 'WAITING', '-', 'Not finished. The next run tries again']),
    ...(waiting.length > 10 ? [['And ' + (waiting.length - 10) + ' more', 'WAITING', '-', 'Not finished either']] : [])];
  const report = { title, status: 'WARN', period: '', kpis: [],
    headline: what + ' did not run fully. It tries again every hour; this is the only email about it today.',
    sections: [{ heading: '', kind: 'table', rows: rows.map((cells) => ({ cells })), columns: [{ label: 'Check', align: 'left' },
      { label: 'Status', align: 'left', badge: true }, { label: 'Count', align: 'right' }, { label: 'What happened', align: 'left' }] }],
    notes: ['Runbook: docs/website_checks.md'], next };
  return { severity: 'WARN', key: 'did_not_run:' + checks.map((check) => check.name).join('+'), short: checks[0].code,
    lines: [...rows.map((row) => '- ' + row.join(' | ')), 'Next: ' + next], report };
};
// ==== END xb_website_checks.js block "not-run" ====
