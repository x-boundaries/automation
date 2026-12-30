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
// ==== END xb_website_checks.js block "answer" ====

// ==== BEGIN xb_website_checks.js block "text" (generated: edit n8n-workflows/shared/xb_website_checks.js, then run n8n-workflows/scripts/generate_website_checks_code.py) ====
// Text of the shop made fit for an email of XB Ops Alert Email, which takes plain ASCII only and refuses an alert that
// holds the name of another alert system. An item called "HEALTH Bar" must not stop its email, so such a name is
// written "Health". XB_ALERT_SYSTEMS is the sender's own list; a test keeps the two equal.
const XB_ALERT_SYSTEMS = ['AC2-STOCK', 'AC2-ARAP', 'ENERGYGRID', 'MEMBER-SYNC', 'HEALTH', 'KIT-RETAG', 'MEMBER-POS', 'XT-CODES', 'AC2-SALES', 'XT-TILL', 'TC-NOTICE', 'CONSIGN-INV', 'SIMBA-INV', 'COURIER', 'NET-SALES', 'WEBSITE'];
function xbShopText(value, max, blank) {
  let text = String(value === null || value === undefined ? '' : value).normalize('NFKD')
    .replace(/[\u2018\u2019]/g, "'").replace(/[\u201c\u201d]/g, '"').replace(/[\u2010-\u2015]/g, '-').replace(/\u00d7/g, 'x')
    .replace(/[^\x20-\x7e]/g, ' ').replace(/ +/g, ' ').trim();
  for (const name of XB_ALERT_SYSTEMS) text = text.split(name).join(name.charAt(0) + name.slice(1).toLowerCase());
  if (text.length > max) text = text.slice(0, max).trim() + '...';
  return text || blank;
}
// ==== END xb_website_checks.js block "text" ====
