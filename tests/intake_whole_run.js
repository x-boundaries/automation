// Walks a whole committed intake export offline, step by step, the way n8n 3.6.4 does (execution order v1: the higher
// step first, a branch finished before the next one starts), against a made-up Gmail and Google Drive.
// Used by tests/test_intake_whole_runs.py, tests/test_consignment_whole_runs.py and tests/test_email_sender_whole_runs.py (the two
// shared email senders, class SenderWorld). A story with `world` brings its own made-up world: a file that gets the parts below and
// returns { play } (tests/website_checks_world.js). No network, no n8n. Code steps run through runCodeStep of tests/n8n_code_runtime.py; which output `$('Step').first()` reads is worked out as n8n does (nearest connection).
//
// "runner fails" is the fault a Code step cannot catch: n8n's task runner is busy, too slow or out of memory, so the code
// never ran. n8n then ignores the step's error output. A step that goes on after an error hands its INPUT to its normal
// output (workflow-execute.ts, handleNodeExecutionError); any other step stops the run. With `error` the step stops on an
// error of its own instead, which does reach its error output.
'use strict';
const crypto = require('crypto');
const fs = require('fs');
const zlib = require('zlib');

const plan = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const runCodeStep = new Function('require', plan.runner + '; return runCodeStep;')(require);
const copy = (value) => JSON.parse(JSON.stringify(value));
const FOLDER = 'application/vnd.google-apps.folder';
class RunnerFails extends Error {}
// No usable answer from a server. n8n puts the whole error object on the error output of an HTTP Request step, not only
// its text: httpCode is the network code when no answer came, else the HTTP status as text (n8n 3.6.4,
// HttpRequestV3.node.ts and node-api.error.ts).
class RequestFails extends Error {
  constructor(given) { super(given.message); this.given = given; }
}
const errorItem = (error) => ({ json: { error: error instanceof RequestFails ? copy(error.given) : String((error && error.message) || error) } });
// Waiting costs no time here: the clock the steps read is moved on instead.
const clock = { now: Date.now, ahead: 0 };
Date.now = () => clock.now() + clock.ahead;
// n8n's own text helper in expressions (string-extensions.js: UTF-8, plain base64).
String.prototype.base64Encode = function () { return Buffer.from(String(this), 'utf8').toString('base64'); };

function walker(workflow, world, settings) {
  const nodes = Object.fromEntries(workflow.nodes.map((node) => [node.name, node]));
  const outputs = (name) => ((workflow.connections[name] || {}).main || []).map((links) => (links || []).map((link) => link.node));
  const sources = {};
  for (const name of Object.keys(workflow.connections)) {
    outputs(name).forEach((targets, output) => targets.forEach((target) => (sources[target] = sources[target] || []).push([name, output])));
  }
  function nearestOutput(step, earlier) {
    const seen = new Set();
    const queue = [step];
    while (queue.length) {
      const at = queue.shift();
      if (seen.has(at)) continue;
      seen.add(at);
      for (const [source, output] of sources[at] || []) {
        if (source === earlier) return output;
        queue.push(source);
      }
    }
    return 0;
  }
  return async function run(start, firstItems, executionId) {
    const ran = {};
    const steps = [];
    const loops = {};
    const refer = (step) => (name) => {
      if (!nodes[name]) throw new Error('no such step: ' + name);
      const items = (output) => {
        if (!ran[name]) throw new Error("Node '" + name + "' hasn't been executed");
        return ran[name].at(-1)[output === undefined ? nearestOutput(step, name) : output] || [];
      };
      return { first: (output) => items(output)[0], last: (output) => items(output).at(-1), all: (output) => items(output),
        get item() { return items()[0]; }, isExecuted: name in ran };
    };
    const $execution = { id: executionId };
    const work = (value, item, step, page = {}) => {
      const $runIndex = (ran[step] || []).length; // 0 the first time a step runs
      if (Array.isArray(value)) return value.map((one) => work(one, item, step, page));
      if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, one]) => [key, work(one, item, step, page)]));
      if (typeof value !== 'string' || !value.startsWith('=')) return value;
      // As n8n (expression.ts, setErrorHandler): a field of something missing gives no value, not an error.
      const solve = (code) => {
        try { return new Function('$json', '$', '$execution', '$runIndex', '$response', 'return (' + code + ')')(item.json, refer(step), $execution, $runIndex, page.$response); } catch (error) {
          if (error instanceof TypeError) return null;
          throw error;
        }
      };
      const code = value.match(/^=\{\{([\s\S]*)\}\}$/);
      if (code && !code[1].includes('}}')) return solve(code[1]);
      // Text with expressions in it, such as a web address.
      if (!/\{\{[\s\S]*?\}\}/.test(value)) throw new Error('expression form not handled: ' + value.slice(0, 60));
      return value.slice(1).replace(/\{\{([\s\S]*?)\}\}/g, (all, one) => solve(one));
    };
    const pairs = (group, item, step) => Object.fromEntries(((group || {}).parameters || []).map((one) => [one.name, work(one.value, item, step)]));

    async function http(node, item) {
      const p = node.parameters;
      const reply = ((p.options || {}).response || {}).response || {};
      const body = !p.sendBody ? undefined : p.contentType === 'binaryData'
        ? Buffer.from(item.binary[p.inputDataFieldName].data, 'base64')
        : p.contentType === 'form-urlencoded' ? pairs(p.bodyParameters, item, node.name) : JSON.parse(work(p.jsonBody, item, node.name));
      const request = { method: p.method, url: work(p.url, item, node.name), query: pairs(p.queryParameters, item, node.name),
        headers: pairs(p.headerParameters, item, node.name), body };
      const paging = (((p.options || {}).pagination || {}).pagination || {});
      if (paging.paginationMode === 'updateAParameterInEachRequest') return pages(node, item, request, paging);
      const answer = world.http(node.name, request);
      if (answer.statusCode >= 400 && !reply.neverError) {
        const message = 'Request failed with status code ' + answer.statusCode;
        throw new RequestFails({ name: 'NodeApiError', httpCode: String(answer.statusCode), message, messages: [message] });
      }
      if (reply.responseFormat === 'file') {
        const file = answer.file || Buffer.from(JSON.stringify(answer.body || {}));
        return { json: reply.fullResponse ? { statusCode: answer.statusCode, headers: answer.headers || {} } : {},
          binary: { [reply.outputPropertyName]: { data: file.toString('base64'), mimeType: 'application/pdf', fileName: 'x.pdf' } } };
      }
      if (reply.responseFormat === 'text') {
        if (!reply.fullResponse) throw new Error('text answer not handled');
        return { json: { statusCode: answer.statusCode, headers: answer.headers || {},
          [reply.outputPropertyName]: answer.file ? answer.file.toString('utf8') : JSON.stringify(answer.body) } };
      }
      return { json: reply.fullResponse ? { statusCode: answer.statusCode, headers: answer.headers || {}, body: answer.body } : answer.body };
    }
    // Page by page as n8n does (request-helpers/pagination.ts): the paging values are merged into the first request too, an
    // error status ends the run of the step only when another page was due, and every page is an item of its own.
    function pages(node, item, request, paging) {
      const merge = (to, from) => Object.entries(from).reduce((all, [key, value]) => ({ ...all,
        [key]: value && typeof value === 'object' && all[key] && typeof all[key] === 'object' ? merge(all[key], value) : value }), { ...to });
      const answers = [];
      let page = { $response: {} };
      while (answers.length < paging.maxRequests) {
        const added = Object.fromEntries(paging.parameters.parameters.map((one) => {
          if (one.type !== 'body') throw new Error('paging parameter not handled: ' + one.type);
          return [one.name, work(one.value, item, node.name, page)];
        }));
        const answer = world.http(node.name, { ...request, body: merge(request.body, added) });
        answers.push({ json: answer.body });
        page = { $response: answer };
        if (work(paging.completeExpression, item, node.name, page)) break;
        if (answer.statusCode >= 400) throw new Error(answer.statusCode + ' - "' + JSON.stringify(answer.body) + '"');
      }
      return answers;
    }
    function gmail(node, item) {
      const p = node.parameters;
      const kind = p.resource + ' ' + p.operation;
      if (kind === 'label getAll') return world.labels();
      if (kind === 'label create') return [world.makeLabel(work(p.name, item, node.name))];
      if (kind === 'message getAll') return world.listed(work(p.filters.labelIds, item, node.name), p.limit);
      const change = { 'message addLabels': 'addLabelIds', 'message removeLabels': 'removeLabelIds' }[kind];
      if (!change) throw new Error('gmail step not handled: ' + kind);
      return [world.modify(node.name, work(p.messageId, item, node.name), { [change]: work(p.labelIds, item, node.name) })];
    }
    async function execute(node, items, previous) {
      const p = node.parameters;
      const kind = node.type.split('.').pop();
      if (kind === 'noOp' || kind === 'executeWorkflowTrigger') return [items];
      if (kind === 'stopAndError') throw new Error(p.errorMessage);
      if (['scheduleTrigger', 'manualTrigger', 'errorTrigger'].includes(kind)) return [items];
      if (kind === 'set') {
        return [items.map((item) => ({ json: Object.assign({}, p.includeOtherFields ? item.json : {}, Object.fromEntries(
          p.assignments.assignments.map((one) => [one.name, one.name in settings ? settings[one.name] : work(one.value, item, node.name)]))) }))];
      }
      if (kind === 'if') {
        const sides = [[], []];
        for (const item of items) {
          sides[p.conditions.conditions.every((one) => work(one.leftValue, item, node.name) === one.rightValue) ? 0 : 1].push(item);
        }
        return sides;
      }
      if (kind === 'wait') {
        const seconds = work(p.amount, items[0], node.name);
        // From 65 seconds on n8n puts the run away and hands the caller nothing back in time (base-execute-context.ts).
        if (p.resume !== 'timeInterval' || p.unit !== 'seconds' || !(seconds > 0 && seconds < 65)) throw new Error('wait not handled: ' + seconds);
        clock.ahead += seconds * 1000;
        world.waits.push(seconds);
        return [items];
      }
      if (kind === 'splitInBatches') {
        const loop = loops[node.name];
        if (!loop) loops[node.name] = { left: items.slice(), done: [] };
        else loop.done.push(...items);
        const { left, done } = loops[node.name];
        if (left.length) return [[], [left.shift()]];
        delete loops[node.name];
        return [done, []];
      }
      if (kind === 'splitOut') { // one list of objects, no other field kept (SplitOut.node.ts)
        if (p.include !== 'noOtherFields') throw new Error('split out not handled: ' + p.include);
        return [items.flatMap((item) => (item.json[p.fieldToSplitOut] || []).map((json) => ({ json: { ...json } })))];
      }
      if (kind === 'code') {
        world.codeRuns[node.name] = (world.codeRuns[node.name] || 0) + 1;
        if (world.runner && ['every step', node.name].includes(world.runner.step) && world.codeRuns[node.name] === (world.runner.nth || 1)) {
          throw world.runner.error ? new Error('unexpected') : new RunnerFails('Task request timed out after 60 seconds');
        }
        const helpers = { getBinaryDataBuffer: async (index, key) => Buffer.from(items[index].binary[key].data, 'base64') };
        const $input = { all: () => items, first: () => items[0], last: () => items.at(-1), item: items[0] };
        return [copy(await runCodeStep(p.jsCode, { $input, $: refer(node.name), items, item: items[0],
          $json: items[0] ? items[0].json : {}, $prevNode: { name: previous }, $execution, helpers },
        world.fixedClock ? { now: Date.now() } : {}))];
      }
      if (kind === 'crypto') {
        return [items.map((item) => ({ json: { ...item.json, [p.dataPropertyName]: crypto.createHash('sha256')
          .update(Buffer.from(item.binary[p.binaryPropertyName].data, 'base64')).digest('hex') } }))];
      }
      if (kind === 'compression') { // it goes by the file's ending; every unpacked file is an item's own (Compression.node.ts)
        return [items.map((item) => {
          const packed = item.binary[p.binaryPropertyName];
          if (p.operation !== 'decompress' || packed.fileExtension !== 'gz') throw new Error('compression not handled');
          return { json: item.json, binary: { [p.outputPrefix + '0']: { data: zlib.gunzipSync(Buffer.from(packed.data, 'base64')).toString('base64') } } };
        })];
      }
      if (kind === 'extractFromFile') {
        // A made-up .xlsx file is a zip's first four bytes and then its rows as JSON; a made-up PDF is its own text.
        return [items.flatMap((item) => {
          const bytes = Buffer.from(item.binary[p.binaryPropertyName || 'data'].data, 'base64');
          if (p.operation !== 'xlsx' && world.unreadable) return [{ json: { text: '' } }];
          return p.operation === 'xlsx' ? JSON.parse(bytes.subarray(4).toString('utf8')).map((json) => ({ json })) : [{ json: { text: bytes.toString('latin1') } }];
        })];
      }
      const answers = [];
      const failed = [];
      for (const item of items) {
        try {
          if (kind === 'executeWorkflow') answers.push({ json: await world.send(node.name, work(p.workflowInputs.value, item, node.name)) });
          else if (kind === 'gmail') answers.push(...gmail(node, item).map((json) => ({ json })));
          else if (kind === 'httpRequest') answers.push(...[].concat(await http(node, item)));
          else if (kind === 'dataTable') answers.push(...world.dataTable(p.operation, work(p.operation === 'get' ? p.filters : p.columns.value, item, node.name), p.limit,
            { table: p.dataTableId.value, filters: work(p.filters, item, node.name) }, item)
            .map((json) => (world.errorBeside ? { json: {}, error: { message: 'data table not reachable' } } : { json }))); // the third form of an error
          else throw new Error('step type not handled: ' + node.type);
        } catch (error) {
          // A Data Table step that goes on after an error catches it itself (router.ts) and hands its input on with the error beside it.
          // So "Retry On Fail" sees no error and never tries again.
          if (kind === 'dataTable' && node.onError) {
            (node.onError === 'continueErrorOutput' ? failed : answers).push({ ...copy(item), error: { message: String(error.message) } });
            continue;
          }
          // As n8n: one item that fails goes to the error output or stays in its place; the other items go on.
          if (items.length === 1 || !node.onError) throw error;
          (node.onError === 'continueErrorOutput' ? failed : answers).push(errorItem(error));
        }
      }
      return [answers, failed];
    }

    // "Retry On Fail" as n8n does (workflow-execute.ts): the whole step again after an error, never after an answer that `neverError` lets pass.
    async function tried(node, items, previous) {
      const tries = node.retryOnFail ? Math.min(5, Math.max(2, node.maxTries || 3)) : 1;
      const calls = world.calls ? world.calls[node.name] : 0;
      for (let n = 1; ; n += 1) {
        try { return await execute(node, items, previous); } catch (error) {
          if (n >= tries || error instanceof RunnerFails) throw error;
          clock.ahead += Math.min(5000, node.waitBetweenTries || 1000);
          if (world.calls) world.calls[node.name] = calls; // a fault at the nth call of a step stays through its tries
        }
      }
    }

    const stack = [{ name: start, items: firstItems, previous: null }];
    let answer = null; // what a called workflow gives its caller: the result of the step that ran last
    while (stack.length) {
      if (steps.length > 5000) throw new Error('endless run');
      const { name, items, previous } = stack.shift();
      const node = nodes[name];
      steps.push(name);
      let result;
      try {
        result = await tried(node, node.executeOnce ? items.slice(0, 1) : items, previous);
      } catch (error) {
        const failed = [errorItem(error)];
        if (error instanceof RunnerFails && ['continueErrorOutput', 'continueRegularOutput'].includes(node.onError)) result = [items];
        else if (node.onError === 'continueErrorOutput') result = [[], failed];
        else if (node.onError === 'continueRegularOutput') result = [failed];
        else return { steps, stopped_at: name, message: String((error && error.message) || error) };
      }
      (ran[name] = ran[name] || []).push(result);
      answer = (result.find((items) => items && items.length) || [{ json: null }])[0].json;
      const next = [];
      outputs(name).forEach((targets, output) => {
        const out = result[output] && result[output].length ? result[output]
          : (output === 0 && node.alwaysOutputData && !result.some((one) => one && one.length) ? [{ json: {} }] : []);
        if (out.length) next.push(...targets.map((target) => ({ name: target, items: out, previous: name })));
      });
      const place = (one) => nodes[one.name].position;
      stack.unshift(...next.sort((a, b) => place(a)[1] - place(b)[1] || place(a)[0] - place(b)[0]));
    }
    return { steps, stopped_at: null, message: '', answer, ...(world.show ? { shown: copy(ran[world.show].at(-1)[0]).map((item) => item.json) } : {}) };
  };
}

class World {
  constructor(pdfs) {
    Object.assign(this, { mail: {}, pdfs, labelList: [{ id: 'INBOX', name: 'INBOX', type: 'system' }], drive: {}, uploads: {},
      made: 0, alerts: [], trials: [], faults: [], refused: [], calls: {}, codeRuns: {}, runner: null, alertsDown: false, trialsDown: false,
      notices: [], noticesDown: false, rows: {}, rowsDown: false, sheet: [] });
    this.folder('FOLDER_PARENT', 'Parent', 'ROOT');
    this.folder('FOLDER_REVIEW', 'Needs review', 'ROOT');
  }
  folder(id, name, parent) {
    this.drive[id] = { id, name, mimeType: FOLDER, parents: [parent], trashed: false, capabilities: { canAddChildren: true }, createdTime: '2026-01-01T00:00:00Z' };
  }
  labels() { return copy(this.labelList); }
  makeLabel(name) {
    if (this.labelList.some((label) => label.name.toLowerCase() === name.toLowerCase())) throw new Error('Label name exists or conflicts');
    const label = { id: 'Label_' + this.labelList.length, name, type: 'user' };
    this.labelList.push(label);
    return { ...label };
  }
  // Gmail lists the newest email first; n8n's simple output keeps internalDate. A label without an id is no filter at all.
  listed(wanted, limit) {
    const ids = wanted.filter((id) => id !== undefined && id !== null);
    return Object.values(this.mail).filter((mail) => ids.every((id) => mail.labels.has(id)))
      .sort((a, b) => Number(b.full.internalDate) - Number(a.full.internalDate)).slice(0, limit)
      .map((mail) => ({ id: mail.full.id, threadId: mail.full.threadId, internalDate: mail.full.internalDate, snippet: '' }));
  }
  modify(step, id, change) {
    if (this.refused.includes(step)) throw new Error('ECONNRESET');
    if (!this.mail[id]) throw new Error('Requested entity was not found');
    const { labels } = this.mail[id];
    (change.addLabelIds || []).forEach((label) => labels.add(label));
    (change.removeLabelIds || []).forEach((label) => labels.delete(label));
    return { id, labelIds: [...labels] };
  }
  async send(step, request) {
    if (step === 'Send Trial Copy') {
      if (this.trialsDown || !request.kind) return { outcome: 'rejected', reason: 'NOTICE_INVALID' };
      this.trials.push(request);
      return { outcome: 'sent', reason: '' };
    }
    if (step === 'Send Result To Accounts') {
      const complete = ['kind', 'ref', 'short'].every((name) => typeof request[name] === 'string' && request[name]) && Array.isArray(request.lines);
      const outcome = !complete ? 'rejected' : this.noticesDown ? 'send_failed' : this.notices.some((one) => one.ref === request.ref) ? 'held' : 'sent';
      if (outcome === 'sent' || outcome === 'rejected') this.notices.push({ outcome, ...copy(request) });
      return { outcome, reason: outcome === 'held' ? 'NOTICE_DUPLICATE' : outcome === 'sent' ? '' : 'NOTICE_INVALID' };
    }
    if (step === 'Add Approval Row') {
      if (this.rowsDown || !request.intake_key) return { outcome: 'failed', reason: 'AP_ROW_SHEET', row_id: '' };
      if (this.rows[request.intake_key]) return { outcome: 'exists', reason: '', row_id: 'x' };
      if (request.check_result === 'LOOK_ONLY') return { outcome: 'failed', reason: 'AP_ROW_MISSING', row_id: '' };
      this.rows[request.intake_key] = copy(request);
      return { outcome: 'added', reason: '', row_id: 'x' };
    }
    const items = [{ json: request }];
    const [{ json: checked }] = await runCodeStep(plan.ops, { $input: { all: () => items, first: () => items[0] }, $: () => { throw new Error('none'); } });
    this.alerts.push({ step, ...copy(request), accepted: checked.valid === true });
    return this.alertsDown || checked.valid !== true ? { ok: false, outcome: 'refused', code: 'x' } : { ok: true, outcome: 'sent', code: '' };
  }
  find(query) {
    if (query === undefined) return Object.values(this.drive);
    const js = query.replace(/'([^']*)' in parents/g, (m, id) => 'f.parents.includes(' + JSON.stringify(id) + ')')
      .replace(/(properties|appProperties) has \{ key='([^']*)' and value='([^']*)' \}/g,
        (m, kind, key, value) => '((f.' + kind + ' || {})[' + JSON.stringify(key) + '] === ' + JSON.stringify(value) + ')')
      .replace(/name = '([^']*)'/g, (m, name) => 'f.name.toLowerCase() === ' + JSON.stringify(name.toLowerCase()))
      .replace(/mimeType = '([^']*)'/g, (m, kind) => 'f.mimeType === ' + JSON.stringify(kind))
      .replace(/trashed = false/g, '!f.trashed').replace(/ and /g, ' && ').replace(/ or /g, ' || ');
    return Object.values(this.drive).filter(new Function('f', 'return (' + js + ')'));
  }
  // Drive answers only with the fields that were asked for.
  only(file, fields) {
    const names = fields.replace(/\([^()]*\)/g, '').split(',');
    return copy(Object.fromEntries(Object.entries(file).filter(([name]) => names.includes(name))));
  }
  http(step, request) {
    this.calls[step] = (this.calls[step] || 0) + 1;
    const fault = this.faults.find((one) => one.step === step && (!one.nth || one.nth === this.calls[step]));
    const answer = fault && !fault.after ? null : this.real(step, request);
    if (fault && fault.lost) throw new Error('ECONNRESET'); // the connection broke: no answer at all
    return fault ? { statusCode: 500, body: { error: { code: 500 } } } : answer;
  }
  real(step, { method, url, query, body }) {
    const { host, pathname, searchParams } = new URL(url);
    let found;
    if (this.pdfs[pathname]) return { statusCode: 200, file: Buffer.from(this.pdfs[pathname], 'base64') };
    if (pathname.endsWith('/users/me/profile')) return { statusCode: 200, body: { messagesTotal: 5 } };
    if (pathname.endsWith('/users/me/labels')) {
      if (method === 'GET') return { statusCode: 200, body: { labels: this.labels() } };
      try { return { statusCode: 200, body: this.makeLabel(body.name) }; } catch (error) { return { statusCode: 409, body: {} }; }
    }
    if ((found = pathname.match(/\/attachments\/([^/]+)$/))) {
      if (!this.pdfs[found[1]]) return { statusCode: 404, body: {} };
      return { statusCode: 200, body: { data: Buffer.from(this.pdfs[found[1]], 'base64').toString('base64url') } };
    }
    if ((found = pathname.match(/\/messages\/([^/]+)\/modify$/))) return this.mail[found[1]] ? { statusCode: 200, body: this.modify(step, found[1], body) } : { statusCode: 404, body: {} };
    if ((found = pathname.match(/\/threads\/([^/]+)$/))) {
      const messages = Object.values(this.mail).map((mail) => mail.full).filter((mail) => mail.threadId === found[1]);
      return messages.length ? { statusCode: 200, body: { id: found[1], messages: copy(messages) } } : { statusCode: 404, body: {} };
    }
    if (host === 'sheets.googleapis.com') return { statusCode: 200, body: { values: copy(this.sheet) } };
    if ((found = pathname.match(/\/messages\/([^/]+)$/))) return { statusCode: 200, body: this.mail[found[1]].full };
    if (host !== 'www.googleapis.com') throw new Error('unknown call: ' + method + ' ' + url);
    if (pathname === '/drive/v3/files' && method === 'GET') {
      const fields = query.fields.match(/files\((.*)\)$/)[1];
      return { statusCode: 200, body: { files: this.find(query.q).map((file) => this.only(file, fields)), incompleteSearch: false } };
    }
    if (pathname === '/drive/v3/files') {
      const id = 'FOLDER_MADE_' + (++this.made);
      this.drive[id] = { id, trashed: false, createdTime: '2026-01-02T00:00:00Z', ...body };
      return { statusCode: 200, body: copy(this.drive[id]) };
    }
    if (pathname === '/upload/drive/v3/files' && method === 'POST') {
      const id = 'UPLOAD_' + (++this.made);
      this.uploads[id] = body;
      return { statusCode: 200, headers: { location: 'https://www.googleapis.com/upload/drive/v3/files?upload_id=' + id }, body: '' };
    }
    if (pathname === '/upload/drive/v3/files') {
      const id = 'FILE_MADE_' + (++this.made);
      this.drive[id] = { id, trashed: false, createdTime: '2026-12-01T00:00:00Z', ...this.uploads[searchParams.get('upload_id')],
        size: String(body.length), sha256Checksum: crypto.createHash('sha256').update(body).digest('hex') };
      return { statusCode: 200, body: { id } };
    }
    const file = this.drive[pathname.split('/').pop()];
    return file ? { statusCode: 200, body: this.only(file, query.fields) } : { statusCode: 404, body: {} };
  }
  path(id) { return !this.drive[id] || ['FOLDER_PARENT', 'FOLDER_REVIEW'].includes(id) ? id : this.path(this.drive[id].parents[0]) + '/' + this.drive[id].name; }
}

// The two shared email senders: a made-up alert log table and Gmail's send. Every row and email of one call is kept.
// What the send step gets back when Gmail's answer is no use. `reached`: Gmail may have the email, so it may never go twice.
const refusal = (status, message) => ({ reached: true, given: { name: 'NodeApiError', httpCode: String(status), message, messages: [status + ' - {"error":{"code":' + status + '}}'] } });
const network = (httpCode, reached, message, raw) => ({ reached, given: { name: 'NodeApiError', httpCode, message, messages: [raw] } });
const GMAIL_FAULTS = {
  ENOTFOUND: network('ENOTFOUND', false, 'The connection cannot be established, this usually occurs due to an incorrect host (domain) value', 'getaddrinfo ENOTFOUND gmail.googleapis.com'),
  EAI_AGAIN: network('EAI_AGAIN', false, 'The DNS server returned an error, perhaps the server is offline', 'getaddrinfo EAI_AGAIN gmail.googleapis.com'),
  ECONNREFUSED: network('ECONNREFUSED', false, 'The service refused the connection - perhaps it is offline', 'connect ECONNREFUSED 192.0.2.1:443'),
  ECONNABORTED: network('ECONNABORTED', true, 'The connection was aborted, perhaps the server is offline', 'timeout of 60000ms exceeded'),
  ETIMEDOUT: network('ETIMEDOUT', true, 'The connection timed out, consider setting the \'Retry on Fail\' option in the node settings', 'connect ETIMEDOUT 192.0.2.1:443'),
  ECONNRESET: network('ECONNRESET', true, 'The connection to the server was closed unexpectedly, perhaps it is offline', 'read ECONNRESET'),
  EPIPE: network('EPIPE', true, 'write EPIPE', 'write EPIPE'),
  ENETUNREACH: network('ENETUNREACH', true, 'connect ENETUNREACH 192.0.2.1:443', 'connect ENETUNREACH 192.0.2.1:443'),
  401: refusal(401, 'Authorization failed - please check your credentials'),
  429: refusal(429, 'The service is receiving too many requests from you'),
  503: refusal(503, 'Service unavailable - try again later or consider setting this node to retry automatically (in the node settings)'),
};
// Gmail of one story. `gmail` lists what happens per try ('' = sent; the last one stays); `slow` is how many seconds a
// failed try takes.
class SenderWorld {
  constructor(story) {
    Object.assign(this, { rows: copy(story.rows || []), runner: story.runner || null, faults: story.gmail_down === true ? ['503'] : story.gmail || [''],
      slow: story.slow || 0, logDown: story.log_down === true, codeRuns: {}, emails: [], waits: [], tries: 0 });
  }
  dataTable(operation, given, limit) {
    if (this.logDown) throw new Error('data table not reachable');
    if (operation === 'insert') {
      this.rows.push({ id: this.rows.length + 1, ...given });
      return [copy(this.rows.at(-1))];
    }
    return copy(this.rows.filter((row) => given.conditions.every((one) => one.condition === 'eq' && row[one.keyName] === one.keyValue)).reverse().slice(0, limit));
  }
  http(step, { method, url, body }) {
    if (method !== 'POST' || url !== 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send') throw new Error('unknown call: ' + method + ' ' + url);
    const name = this.faults[Math.min(this.tries, this.faults.length - 1)];
    this.tries += 1;
    const fault = name && GMAIL_FAULTS[name];
    if (name && !fault) throw new Error('unknown Gmail fault: ' + name);
    if (fault) clock.ahead += this.slow * 1000;
    if (fault && !fault.reached) throw new RequestFails(fault.given);
    this.emails.push(body.raw === undefined ? null : body.raw);
    if (fault) throw new RequestFails(fault.given);
    if (typeof body.raw !== 'string' || !body.raw) throw new RequestFails(refusal(400, 'Bad request - please check your parameters').given);
    return { statusCode: 200, body: { id: 'sent-1' } };
  }
}
async function callSender(story) {
  const world = new SenderWorld(story);
  const before = world.rows.length;
  clock.ahead = 0;
  const result = await walker(JSON.parse(fs.readFileSync(story.sender, 'utf8')), world, story.settings || {})(
    'When Called By Another Workflow', [{ json: story.request }], '4321');
  return { ...result, emails: world.emails, tries: world.tries, waits: world.waits, took: clock.ahead / 1000, rows: world.rows, new_rows: world.rows.slice(before) };
}

// One story: made-up emails, then a list of things that happen. Every run of the workflow gives one snapshot.
async function play(story) {
  const workflow = JSON.parse(fs.readFileSync(story.workflow, 'utf8'));
  const world = new World(story.pdfs);
  const run = walker(workflow, world, story.settings);
  const ids = Object.fromEntries(Object.entries(story.mails).map(([key, mail]) => [key, mail.id]));
  for (const mail of Object.values(story.mails)) world.mail[mail.id] = { full: mail, labels: new Set(['INBOX']) };
  const files = () => Object.values(world.drive).filter((file) => !file.mimeType.startsWith('application/vnd.google-apps.') && !file.trashed);
  const shots = [];
  for (const [what, ...given] of story.events) {
    if (what === 'year') { world.folder('Y' + given[0], String(given[0]), 'FOLDER_PARENT'); world.folder('B' + given[0], 'Bills', 'Y' + given[0]); }
    else if (what === 'refuse') world.refused = given;
    else if (what === 'fault') world.faults = given;
    else if (what === 'runner fails') [world.runner = null] = given;
    else if (what === 'no PDF can be read') [world.unreadable] = given;
    else if (what === 'alerts down') [world.alertsDown] = given;
    else if (what === 'trial copies down') [world.trialsDown] = given;
    else if (what === 'notices down') [world.noticesDown] = given;
    else if (what === 'approval rows down') [world.rowsDown] = given;
    else if (what === 'price list') {
      const [id, modifiedTime, values] = given;
      world.sheet = values;
      world.drive[id] = { id, name: 'Prices', mimeType: 'application/vnd.google-apps.spreadsheet', parents: ['ROOT'], trashed: false, modifiedTime };
    } else if (what === 'spoil the stored files') files().filter((file) => !given[1] || file.name.endsWith(given[1])).forEach((file) => Object.assign(file, given[0]));
    else if (what === 'new emails' || what === 'every morning' || what === 'start at') {
      world.calls = {};
      world.codeRuns = {};
      const from = { alerts: world.alerts.length, trials: world.trials.length, notices: world.notices.length };
      const items = what === 'new emails' ? given.map((key) => ({ json: { id: ids[key], threadId: story.mails[key].threadId, internalDate: story.mails[key].internalDate } })) : [{ json: { timestamp: 'x' } }];
      const execution = String(4321 + shots.length);
      const result = await run(what === 'new emails' ? story.first || 'Intake Settings' : what === 'start at' ? given[0] : story.daily, items, execution);
      shots.push({ ...result, execution, alerts: world.alerts.slice(from.alerts), trials: world.trials.slice(from.trials),
        notices: world.notices.slice(from.notices), approval_rows: Object.keys(world.rows),
        sound: files().every((file) => file.sha256Checksum === ((file.properties || {}).consignNoteSha256 || (file.properties || {}).consignSha256)),
        files: files().map((file) => world.path(file.id)),
        from: files().map((file) => Object.keys(ids).find((key) => Object.values(file.properties || {}).includes(ids[key])) || ''),
        review_folders: Object.values(world.drive).filter((file) => (file.appProperties || {}).simbaReviewFolder).length,
        labels: Object.fromEntries(Object.entries(ids).map(([key, id]) => [key, [...world.mail[id].labels]
          .map((label) => world.labelList.find((one) => one.id === label).name).sort()])) });
    } else throw new Error('unknown event: ' + what);
  }
  return shots;
}

(async () => {
  const results = [];
  const parts = { walker, copy, clock, SenderWorld, noAnswer: (name) => new RequestFails(GMAIL_FAULTS[name].given) };
  for (const story of plan.stories) {
    results.push(await (story.world ? require(story.world)(parts).play(story) : story.sender ? callSender(story) : play(story)));
  }
  process.stdout.write(JSON.stringify(results));
})().catch((error) => { console.error(error); process.exit(1); });
