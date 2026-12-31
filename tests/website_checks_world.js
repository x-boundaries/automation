// A made-up Shopify shop with its visitors, the tables of the website checks and the committed alert sender, for tests/intake_whole_run.js.
// Used by tests/test_xb_website_checks.py. No network, no n8n, no real shop: every order and item comes from the test.
//
// The shop answers a GraphQL query with the fields that query names and nothing else, ends a list where `first` says so, and
// refuses a query that costs more than Shopify allows (shopify.dev, "GraphQL Admin API rate limits": 1,000 points for one query, an
// object is 1, a list is sized by `first`). A search it does not understand is ignored and warned about, as Shopify does
// (shopify.dev, "Shopify API search syntax"). It also refuses a query that names a field for which the app has no right
// (shopify.dev, "Access scopes", and "Migrate to the read_locations scope": read_inventory opens the ID of a shop only).
// Each sign-in step stands for one app with its own rights. Visitor counts are asked for in ShopifyQL, and every number comes back
// as text (shopify.dev, "shopifyqlQuery"); a question it does not understand gives no table but a parse error.
// The shop's public pages open for anybody. `pages` says what a page does instead: an HTTP status, 'lost' for no answer, or its text.
'use strict';
const fs = require('fs');

const MAX_COST = 1000;
const RIGHTS = ['read_orders', 'read_products', 'read_inventory', 'read_locations'];
const NEEDS = { shopifyqlQuery: 'read_reports', risk: 'read_orders', orders: 'read_orders', order: 'read_orders', variant: 'read_products', product: 'read_products', productVariants: 'read_products', productsCount: 'read_products', inventoryLevels: 'read_inventory' };
const refused = (fields, rights, parent) => fields.flatMap((field) => {
  const needs = parent === 'location' ? (field.name === 'id' ? 'read_inventory' : 'read_locations') : NEEDS[field.name];
  return (needs && !rights.includes(needs) ? [field.name + ' field. Required access: `' + needs + '`'] : []).concat(field.inner ? refused(field.inner, rights, field.name) : []);
});

function parseQuery(text) {
  const tokens = text.match(/"(?:[^"\\]|\\.)*"|\$?\w+|[{}()[\]:,!]/g);
  let at = 0;
  const take = (wanted) => {
    if (wanted && tokens[at] !== wanted) throw new Error('query: expected ' + wanted + ', found ' + tokens[at]);
    return tokens[at++];
  };
  const value = () => {
    const token = take();
    if (token === '[') { const list = []; while (tokens[at] !== ']') { list.push(value()); if (tokens[at] === ',') at += 1; } take(']'); return () => list.map((one) => one({})); }
    if (token.startsWith('$')) return (variables) => variables[token.slice(1)];
    if (token.startsWith('"')) return () => JSON.parse(token);
    return () => (/^\d+$/.test(token) ? Number(token) : token === 'true' ? true : token === 'false' ? false : token);
  };
  const fields = () => {
    const found = [];
    take('{');
    while (tokens[at] !== '}') {
      let name = take();
      const alias = name;
      if (tokens[at] === ':') { take(); name = take(); }
      const args = {};
      if (tokens[at] === '(') {
        take('(');
        while (tokens[at] !== ')') { const key = take(); take(':'); args[key] = value(); if (tokens[at] === ',') take(); }
        take(')');
      }
      found.push({ name, alias, args, inner: tokens[at] === '{' ? fields() : null });
    }
    take('}');
    return found;
  };
  if (take() !== 'query') throw new Error('only queries are allowed here');
  while (tokens[at] !== '{') at += 1;
  return fields();
}

const argsOf = (field, variables) => Object.fromEntries(Object.entries(field.args).map(([key, one]) => [key, one(variables)]));
const cost = (fields, variables) => fields.reduce((sum, field) => {
  if (!field.inner) return sum;
  const { first } = argsOf(field, variables);
  return sum + 1 + cost(field.inner, variables) * (first || 1);
}, 0);

function pick(fields, value, variables) {
  return Object.fromEntries(fields.map((field) => {
    if (!(field.name in value)) throw new Error('the shop has no field ' + field.name);
    let found = value[field.name];
    if (typeof found === 'function') found = found(argsOf(field, variables));
    if (field.inner) {
      if (Array.isArray(found)) found = found.map((one) => pick(field.inner, one, variables));
      else if (found !== null) found = pick(field.inner, found, variables);
    } else if (found !== null && typeof found === 'object' && !PLAIN.includes(field.name)) throw new Error('the field ' + field.name + ' needs a selection');
    return [field.alias, found];
  }));
}

const PLAIN = ['rows', 'parseErrors', 'parseWarnings']; // lists that are asked for without a selection

const QUESTION = /^FROM sessions SHOW ([a-z_, ]+) (TIMESERIES day|GROUP BY day, session_country)(?: WHERE human_or_bot_session = '(human|bot)')? SINCE (\S+) UNTIL (\S+)(?: HAVING (\w+) >= (\d+))?(?: ORDER BY day ASC)?(?: LIMIT (\d+))?$/;
const FIGURES = { sessions: 'visitors', sessions_that_reached_checkout: 'checkouts', sessions_that_completed_checkout: 'orders' };
function visitorCounts(visits, question, lost) {
  const asked = QUESTION.exec(question);
  const names = asked ? asked[1].split(', ') : [];
  if (!asked || !names.every((name) => name in FIGURES)) return { parseErrors: ['Line 1: this question is not understood'], parseWarnings: [], tableData: null };
  const [, , by, kind, since, until, having, least, limit] = asked;
  const found = {};
  const add = (day, country, one) => {
    const key = by === 'TIMESERIES day' ? day : day + ' ' + country;
    found[key] = found[key] || { day, ...(by === 'TIMESERIES day' ? {} : { session_country: country }), ...Object.fromEntries(names.map((name) => [name, 0])) };
    names.forEach((name) => { found[key][name] += one[FIGURES[name]] || 0; });
  };
  if (by === 'TIMESERIES day') for (let at = Date.parse(since); at <= Date.parse(until); at += 24 * 3600000) add(new Date(at).toISOString().slice(0, 10), null, {});
  visits.filter((one) => one.day >= since && one.day <= until && (!kind || (kind === 'bot') === (one.bot === true))).forEach((one) => add(one.day, one.country, one));
  const rows = Object.values(found).filter((row) => row.day !== lost && (!having || row[having] >= Number(least))).sort((a, b) => (a.day < b.day ? -1 : a.day > b.day ? 1 : 0)).slice(0, limit ? Number(limit) : 1000)
    .map((row) => Object.fromEntries(Object.entries(row).map(([key, value]) => [key, typeof value === 'number' ? String(value) : value])));
  return { parseErrors: [], parseWarnings: [], tableData: { columns: ['day', ...(by === 'TIMESERIES day' ? [] : ['session_country']), ...names].map((name) => ({ name })), rows } };
}

const list = (all) => ({ first, after }) => {
  const start = after ? Number(after.slice(1)) + 1 : 0;
  const nodes = all.slice(start, start + first);
  return { nodes, pageInfo: { hasNextPage: start + first < all.length, endCursor: nodes.length ? 'c' + (start + nodes.length - 1) : null } };
};

module.exports = ({ walker, copy, clock, SenderWorld }) => {
  class WebsiteWorld {
    constructor(story) {
      Object.assign(this, { orders: [], items: {}, products: [], tables: { runs: [], orders: [] }, tableNames: story.tables, fault: null, tablesDown: [],
        runner: null, codeRuns: {}, requests: [], sent: [], senderDown: false, fixedClock: true, recentOrders: true, ignoreSearch: false,
        rights: RIGHTS, apps: {}, signedIn: [], visits: [], savesLeft: Infinity, insertsLost: 0, lostSizes: [], internet: true, pages: {}, waits: [] });
      this.senderFile = JSON.parse(fs.readFileSync(story.sender, 'utf8'));
      this.mail = new SenderWorld({});
      this.mail.fixedClock = true;
      if (this.tableNames.log) this.tables.log = this.mail.rows; // the sender's own log
    }
    now() { return new Date(Date.now()).toISOString(); }
    order(one) {
      return { ...one, lineItems: list(one.lines.map(([item, quantity]) => {
        const thing = this.items[item];
        return { title: thing.title, variantTitle: thing.size, sku: thing.code, quantity, currentQuantity: 0,
          variant: thing.gone ? null : { id: 'gid://shopify/ProductVariant/' + item, sellableOnlineQuantity: thing.missing === 'website' ? null : Object.entries(thing.shops).reduce((sum, [name, count]) => sum + ((thing.offline || []).includes(name) ? 0 : count), 0),
            inventoryPolicy: thing.oversell ? 'CONTINUE' : 'DENY',
            product: { status: thing.status || 'ACTIVE', onlineStoreUrl: thing.hidden ? null : 'https://shop.example.com/products/' + item },
            inventoryItem: { tracked: !thing.untracked, inventoryLevels: list(Object.entries(thing.shops).map(([name, count]) => (
              { location: { name, fulfillsOnlineOrders: thing.missing === 'online' ? null : !(thing.offline || []).includes(name) },
                quantities: ({ names }) => (thing.missing === 'all' ? [] : names.map((one) => ({ name: one, quantity: thing.missing === 'shop' ? null : count }))) }))) } } };
      })) };
    }
    // The sizes of the products that a search by status finds, oldest first, each with its product as Shopify hands it out.
    prices(text) {
      if (text !== 'product_status:active') throw new Error('search not understood: ' + text);
      const found = this.products.filter((one) => this.ignoreSearch || one.status === 'ACTIVE');
      return found.flatMap((one) => one.sizes.map(([title, price, was], at) => ({ id: one.number * 1000 + at, title, price, compareAtPrice: was,
        product: { id: 'gid://shopify/Product/' + one.number, title: one.title, status: one.status,
          variantsCount: { count: one.sizes.length, precision: 'EXACT' } } }))).sort((a, b) => a.id - b.id)
        .filter((one) => !this.lostSizes.includes(one.id)).map((one) => ({ ...one, id: 'gid://shopify/ProductVariant/' + one.id }));
    }
    search(text, warnings) {
      if (this.ignoreSearch) { // `silently`: without the warning that Shopify usually gives
        if (this.ignoreSearch !== 'silently') warnings.push({ field: 'status', message: 'Invalid search field for this query.' });
        return () => true;
      }
      const tests = text.match(/\([^()]*\)|[^ ()]+/g).map((term) => {
        if (term.startsWith('(')) { // Shopify: a group in parentheses; OR stands between its terms
          const either = term.slice(1, -1).split(' OR ').map((one) => this.search(one, warnings));
          return (one) => either.some((test) => test(one));
        }
        const found = /^(status|updated_at|created_at|risk_level):(>=)?'?([^']*)'?$/.exec(term);
        if (!found) throw new Error('search not understood: ' + term);
        const [, field, from, wanted] = found;
        if (field === 'risk_level') {
          if (from || !['high', 'medium', 'low', 'none', 'pending'].includes(wanted)) throw new Error('search not understood: ' + term);
          return (one) => ((one.risk || {}).assessments || []).some((mark) => mark.riskLevel === wanted.toUpperCase());
        }
        if (field === 'status') return (one) => wanted === 'cancelled' && one.cancelledAt !== null;
        if (from !== '>=' || Number.isNaN(Date.parse(wanted))) throw new Error('search not understood: ' + term);
        return (one) => Date.parse(one[field === 'updated_at' ? 'updatedAt' : 'createdAt']) >= Date.parse(wanted);
      });
      return (one) => tests.every((test) => test(one));
    }
    http(step, request) {
      this.requests.push({ step, url: request.url, headers: request.headers, body: request.body });
      // One fault or a list of them; `order` and `next_page` narrow a fault down to one order and to its later pages.
      const fault = [].concat(this.fault || []).find((one) => one.step === step && (!one.order || one.order === request.body.variables.id)
        && (!one.next_page || request.body.variables.after !== null));
      if (fault) {
        if (fault.lost) throw new Error('ECONNRESET');
        return copy(fault.answer);
      }
      if (request.method === 'GET') return this.publicPage(new URL(request.url));
      if (request.url.endsWith('/admin/oauth/access_token')) {
        this.signedIn.push(step);
        return { statusCode: 200, body: { access_token: 'fake-access-token-' + (this.signedIn.length - 1), expires_in: 86399 } };
      }
      const app = this.signedIn[String(request.headers['X-Shopify-Access-Token']).split('fake-access-token-')[1]];
      if (!app) return { statusCode: 401, body: { errors: '[API] Invalid API key or access token (unrecognized login or wrong password)' } };
      const { query, variables } = request.body;
      const fields = parseQuery(query);
      const points = cost(fields, variables);
      this.cost = Math.max(this.cost || 0, points);
      if (points > MAX_COST) return { statusCode: 200, body: { errors: [{ message: 'Query cost is ' + points, extensions: { code: 'MAX_COST_EXCEEDED' } }] } };
      const denied = refused(fields, this.apps[app] || this.rights, '');
      if (denied.length) return { statusCode: 200, body: { data: null, errors: denied.map((one) => ({ message: 'Access denied for ' + one + ' access scope.', extensions: { code: 'ACCESS_DENIED' } })) } };
      const warnings = [];
      const root = {
        orders: ({ first, after, query: search }) => {
          const all = search.startsWith('created_at') && !this.recentOrders ? [] : this.orders.filter(this.search(search, warnings));
          return list(all.map((one) => this.order(one)))({ first, after });
        },
        shopifyqlQuery: ({ query: question }) => Object.assign(visitorCounts(this.visits, question, this.loseDay), this.countsWith),
        productVariants: ({ first, after, query: search }) => list(this.prices(search))({ first, after }),
        productsCount: ({ query: search }) => {
          if (search !== 'status:active') throw new Error('search not understood: ' + search);
          return { precision: 'EXACT', ...this.countWith, count: this.products.filter((one) => one.status === 'ACTIVE').length };
        },
        order: ({ id }) => { const one = this.orders.find((order) => order.id === id); return one ? this.order(one) : null; },
      };
      return { statusCode: 200, body: { data: pick(fields, root, variables), extensions: { cost: { requestedQueryCost: points },
        ...(warnings.length ? { search: [{ path: ['orders'], warnings }] } : {}) } } };
    }
    // The shop's public pages, and the two well-known sites that say whether this computer has internet.
    publicPage({ hostname, pathname }) {
      const known = { 'www.google.com/generate_204': 204, 'www.cloudflare.com/cdn-cgi/trace': 200 }[hostname + pathname];
      const does = known ? this.pages[hostname] ?? known : hostname === 'shop.example.com' && ['/', '/collections'].includes(pathname) ? this.pages[pathname] ?? 200 : 'lost';
      if (!this.internet || does === 'lost') throw new Error('getaddrinfo ENOTFOUND ' + hostname);
      const [statusCode, text] = typeof does === 'number' ? [does, '<html><script src="/cdn/shop/fake.js"></script><script>window.Shopify = {};</script></html>'] : [200, does];
      return { statusCode, headers: this.pageHeaders || {}, file: Buffer.from(text) };
    }
    dataTable(operation, given, limit, { table, filters }, item) {
      const name = Object.keys(this.tableNames).find((one) => this.tableNames[one].id === table);
      if (!name) throw new Error('unknown table ' + table);
      if (this.tablesDown.includes(name) || this.tablesDown.includes(name + ' ' + operation)) {
        // n8n hands the input on as the result for some table errors, and an error item for others.
        if (this.echo) return [copy(item.json)];
        throw new Error('data table not reachable');
      }
      if (operation === 'insert' && this.insertsLost-- > 0) throw new Error('data table is busy');
      if (operation === 'upsert' && this.savesLeft-- <= 0) throw new Error('data table not reachable');
      // `logReadAt`: the log as this run read it, before another run at the same time wrote its rows.
      const rows = name === 'log' && this.logReadAt ? this.tables.log.filter((row) => row.sent_at < this.logReadAt) : this.tables[name];
      const { columns } = this.tableNames[name];
      const fits = (row) => ((filters || {}).conditions || []).every((one) => {
        if (one.condition !== 'eq' || !(one.keyName in columns)) throw new Error('filter not handled: ' + JSON.stringify(one));
        return row[one.keyName] === one.keyValue;
      });
      if (operation === 'get') { const found = rows.filter(fits).reverse(); return copy(limit === undefined ? found : found.slice(0, limit)); }
      for (const [key, value] of Object.entries(given)) {
        if (!(key in columns)) throw new Error("unknown column name '" + key + "'");
        if (typeof value !== columns[key]) throw new Error('column ' + key + ' takes a ' + columns[key] + ', not ' + JSON.stringify(value));
      }
      const known = operation === 'upsert' ? rows.filter(fits) : [];
      if (operation === 'upsert' && !((filters || {}).conditions || []).length) throw new Error('At least one condition is required');
      if (known.length) { known.forEach((row) => Object.assign(row, given)); return copy(known); }
      if (!['insert', 'upsert'].includes(operation)) throw new Error('table operation not handled: ' + operation);
      rows.push({ id: rows.length + 1, ...Object.fromEntries(Object.keys(columns).map((key) => [key, null])), ...given });
      return [copy(rows.at(-1))];
    }
    async send(step, request) {
      if (this.senderDown === true || this.senderDown === step || (this.senderDrops || []).shift()) throw new Error('the alert sender did not run');
      const posted = this.mail.emails.length;
      const { answer } = await walker(this.senderFile, this.mail, {})('When Called By Another Workflow', [{ json: copy(request) }], '4321');
      this.sent.push({ step, request: copy(request), answer, emails: this.mail.emails.slice(posted) });
      return answer;
    }
  }

  // One story: a list of things that happen. Every run of the workflow gives one snapshot.
  async function play(story) {
    const workflow = JSON.parse(fs.readFileSync(story.workflow, 'utf8'));
    const world = new WebsiteWorld(story);
    const shots = [];
    for (const [what, given] of story.events) {
      if (what === 'at') clock.ahead = Date.parse(given) - clock.now();
      else if (what === 'pages') world.pages = given;
      else if (what === 'item') Object.assign(world.items[given.id] = world.items[given.id] || {}, given);
      else if (what === 'order') {
        world.orders = world.orders.filter((one) => one.id !== given.id).concat({ createdAt: world.now(), updatedAt: world.now(), cancelledAt: null, cancelReason: null, ...given });
      } else if (what === 'product') world.products = world.products.filter((one) => one.number !== given.number).concat(given);
      else if (what === 'visits') world.visits = world.visits.filter((one) => one.day !== given[0].day).concat(given);
      else if (what === 'sender cannot log') world.mail.logDown = given;
      else if (what === 'sender drops') world.senderDrops = given; // one entry per email from now on: null lets it through
      else if (what === 'gmail') Object.assign(world.mail, { faults: given, tries: 0 });
      else if (what === 'sender does not know WEBSITE') world.senderFile = JSON.parse(JSON.stringify(world.senderFile).replaceAll('WEBSITE', 'WEBSITE-OLD'));
      else if (what === 'log cleaned') { // rows sent before that time are gone; the table stays the same one
        const kept = world.mail.rows.filter((row) => row.sent_at >= given);
        world.mail.rows.splice(0, Infinity, ...kept);
      } else if (what === 'log') world.mail.rows.push(...given); // emails that the sender sent before
      else if (what === 'no longer shown') world.orders = world.orders.filter((one) => one.id !== given);
      else if (what === 'set') Object.assign(world, given);
      else if (what === 'run') {
        if (world.forgetTold) world.tables.runs.forEach((row) => { row.told = null; });
        const from = { sent: world.sent.length, requests: world.requests.length };
        world.codeRuns = {};
        const run = await walker(workflow, world, { ...story.settings, ...given })(story.start, [{ json: {} }], String(5000 + shots.length));
        shots.push({ ...run, sent: copy(world.sent.slice(from.sent)), requests: copy(world.requests.slice(from.requests)),
          tables: copy(world.tables), cost: world.cost });
      } else throw new Error('unknown event: ' + what);
    }
    return shots;
  }
  return { play };
};
