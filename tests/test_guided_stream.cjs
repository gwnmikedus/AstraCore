// The guided setup draws each answer card as soon as it is planned, shows the queue honestly and warms
// the next question in the background (#85).
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const plain = value => JSON.parse(JSON.stringify(value));   // objects from the page's own realm

function client(fetch, now = Date.now) {
  const context = {
    document: {querySelector: () => ({content: 'test-csrf'}), addEventListener() {}},
    fetch, Date: {now}, location: {}, TextDecoder, Uint8Array,
    setTimeout: callback => callback(),
  };
  context.window = context;
  vm.runInNewContext(readFileSync(path.join(__dirname, '../src/astracore/static/js/astracore.js'), 'utf8'), context);
  return context;
}

// A streamed response whose body arrives in the given text chunks (split anywhere, even inside a line).
function streamed(chunks, onRead = () => {}) {
  const encoder = new TextEncoder();
  const queue = [...chunks];
  return {status: 200, ok: true, headers: {get: () => 'application/x-ndjson'},
    body: {getReader: () => ({
      read: async () => { onRead(); return queue.length ? {value: encoder.encode(queue.shift()), done: false} : {done: true}; },
      cancel: async () => {},
    })}};
}

test('streamed events reach the page one by one, even split across chunks', async () => {
  const seen = [];
  let request;
  const {AC} = client(async (url, options) => {
    request = options;
    return streamed(['{"queue": {"ahead": 2, "eta": 6}}\n{"card": {"id"', ': 1}}\n', '{"card": {"id": 2}}\n{"done": true}\n']);
  });
  const end = await AC.postStream('/pi/api/whatif', {options: []}, {onEvent: e => seen.push(e)});
  assert.deepEqual(plain(end), {done: true});
  assert.deepEqual(plain(seen), [{queue: {ahead: 2, eta: 6}}, {card: {id: 1}}, {card: {id: 2}}]);
  assert.equal(JSON.parse(request.body).stream, true);
  assert.equal(request.headers['X-CSRF-Token'], 'test-csrf');
});

test('the first card is shown before the rest of the stream has arrived', async () => {
  const seen = [];
  let reads = 0;
  const {AC} = client(async () => streamed(['{"card": {"id": 1}}\n', '{"card": {"id": 2}}\n{"done": true}\n'], () => {
    reads++;
    if (reads === 2) assert.deepEqual(plain(seen), [{card: {id: 1}}]);   // drawn before the second chunk is read
  }));
  await AC.postStream('/pi/api/whatif', {}, {onEvent: e => seen.push(e)});
  assert.equal(seen.length, 2);
});

test('a busy stream waits and asks again; cards already planned come back from the cache', async () => {
  let calls = 0, busy = 0;
  const seen = [];
  const {AC} = client(async () => ++calls === 1
    ? streamed(['{"card": {"id": 1}}\n{"busy": true, "retry_after": 1}\n'])
    : streamed(['{"card": {"id": 1}}\n{"card": {"id": 2}}\n{"done": true}\n']));
  const end = await AC.postStream('/pi/api/whatif', {}, {onEvent: e => seen.push(e), onBusy: () => busy++});
  assert.deepEqual(plain(end), {done: true});
  assert.equal(calls, 2);
  assert.equal(busy, 1);
});

test('replies that are not streams are handled like AC.post', async () => {
  const conflict = client(async () => ({status: 409, ok: false, headers: {get: () => 'application/json'},
    clone() { return this; }, json: async () => ({superseded: true})}));
  assert.deepEqual(plain(await conflict.AC.postStream('/pi/api/whatif', {})), {superseded: true});

  let calls = 0;
  const queued = client(async () => ++calls === 1
    ? {status: 503, ok: false, headers: {get: () => 'application/json'}, clone() { return this; }, json: async () => ({busy: true})}
    : streamed(['{"done": true}\n']));
  assert.deepEqual(plain(await queued.AC.postStream('/pi/api/whatif', {})), {done: true});

  const aborted = client(async () => { const e = new Error('aborted'); e.name = 'AbortError'; throw e; });
  assert.deepEqual(plain(await aborted.AC.postStream('/pi/api/whatif', {})), {superseded: true});

  const cut = client(async () => streamed(['{"card": {"id": 1}}\n']));
  assert.match((await cut.AC.postStream('/pi/api/whatif', {})).error, /stopped early/);
});

test('without a readable body the whole stream is read at once', async () => {
  const seen = [];
  const {AC} = client(async () => ({status: 200, ok: true, headers: {get: () => 'application/x-ndjson'},
    text: async () => '{"card": {"id": 1}}\n{"error": "Could not compare these setups."}\n'}));
  const end = await AC.postStream('/pi/api/whatif', {}, {onEvent: e => seen.push(e)});
  assert.deepEqual(plain(seen), [{card: {id: 1}}]);
  assert.equal(end.error, 'Could not compare these setups.');
});

// ---- guide.html -------------------------------------------------------------------------------
const guide = readFileSync(path.join(__dirname, '../src/astracore/modules/pi/templates/pi/guide.html'), 'utf8') + readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
const code = guide.slice(guide.indexOf('function stepOptions(step)'), guide.indexOf('// The same answers as a table'));

function wizard(events) {
  const posts = [], painted = [], chosen = [], hints = [];
  const steps = [
    {id: 'cycle', options: [{id: 1, patch: {cycle_days: 1}}, {id: 3, patch: {cycle_days: 3}}], match: st => +st.cycle_days},
    {id: 'tier', options: [{id: 1, patch: {max_tier: 1}}, {id: 2, patch: {max_tier: 2}}], match: st => +st.max_tier},
    {id: 'plan', title: 'Your plan'},
  ];
  let release;
  const timers = [];
  const context = {
    STEPS: steps, cur: 0, st: {home_system: 'Fictional Home', cycle_days: 3, max_tier: 2, selected_constellations: [1]}, seq: 0, comparisonRequest: null, saving: false,
    results: {}, complete: {}, resultBasis: {}, comparisonFailed: {}, picks: {}, saved: {}, answered: new Set(), SELL_COVERAGE: {}, API: '/pi/api', AbortController, JSON, Object,
    FLOW: require('../src/astracore/static/js/guide-flow.js'),
    setTimeout: callback => timers.push(callback), clearTimeout: id => { if (id) timers[id - 1] = null; },
    $: () => ({innerHTML: '', textContent: '', set onclick(f) {}}),
    needsOwnTrip: () => false, setHint: text => hints.push(text), compareBase: () => ({...context.st}),
    recommend: () => 3,
    paint: step => painted.push(JSON.stringify(Object.keys(context.results[step.id] || {})) + (context.complete[step.id] ? ' done' : '')),
    nextIndex(index) { return index + 1; },
    choose(step, id) { chosen.push(id); context.picks[step.id] = id; Object.assign(context.st, step.options.find(o => o.id === id).patch); context.prefetchNext(step); },
    AC: {
      post: async (url, body) => { posts.push({url, body}); return {queued: 2}; },
      postStream: (url, body, opts) => new Promise(resolve => { release = () => {
        for (const e of events) opts.onEvent(e);
        resolve({done: true});
      }; posts.push({url, body}); }),
    },
  };
  vm.createContext(context);
  vm.runInContext(guide.match(/^const routineOnly = .*$/m)[0] + code, context);
  const flush = () => { const due = timers.splice(0); due.forEach(f => f && f()); };
  return {context, steps, posts, painted, chosen, hints, flush, release: () => release()};
}

test('cards are drawn as they arrive; the suggestion waits for every card', async () => {
  const {context, steps, painted, chosen, hints, release} = wizard([
    {queue: {ahead: 2, solves: 3, eta: 6}},
    {card: {id: 3, totals: {}}},
    {queue: {ahead: 0, solves: 0, eta: 0}},
    {card: {id: 1, totals: {}}},
  ]);
  const loading = context.load(steps[0]);
  assert.deepEqual(chosen, []);
  release();
  await loading;
  assert.deepEqual(painted, ['[]', '["3"]', '["1","3"]']);   // each card as it arrives, then all
  assert.deepEqual(chosen, [3]);
  assert.equal(context.complete.cycle, true);
  assert.match(hints[0], /2 pilots ahead of you, about 6 s/);
  assert.equal(hints[1], 'Comparing setups with your characters…');
});

test('a picked answer warms the next question with that answer, at low priority', async () => {
  const {context, steps, posts, flush, release} = wizard([{card: {id: 1, totals: {}}}, {card: {id: 3, totals: {}}}]);
  const loading = context.load(steps[0]);
  release();
  await loading;
  assert.equal(posts.filter(p => p.body.prefetch).length, 0);   // a short pause first: quick re-picks send one
  flush();
  const warm = posts.filter(p => p.body.prefetch);
  assert.equal(warm.length, 1);
  assert.equal(warm[0].url, '/pi/api/whatif');
  assert.equal(warm[0].body.base.cycle_days, 3);
  assert.deepEqual(warm[0].body.options.map(o => o.id), [1, 2]);
});

test('nothing is warmed after the last question or once the pilot has moved on', () => {
  const {context, steps, posts, flush} = wizard([]);
  context.prefetchNext(steps[1]);                       // next is the plan result: no cards to warm
  context.cur = 1;
  context.prefetchNext(steps[0]);                       // the pilot already left this question
  flush();
  assert.deepEqual(posts, []);
});

test('queue text is honest and short', () => {
  const {context} = wizard([]);
  assert.equal(context.queueText(null), 'Comparing setups with your characters…');
  assert.equal(context.queueText({ahead: 0, eta: 3}), 'Comparing setups with your characters…');
  assert.match(context.queueText({ahead: 1, eta: 0}), /1 pilot ahead of you, about 1 s/);
  assert.match(context.queueText({ahead: 12, eta: 150}), /12 pilots ahead of you, about 3 min/);
});

// ---- extra solves only on request -------------------------------------------------------------
function lazyPage(source, start, end, extra = {}) {
  const nodes = new Map();
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, {id, innerHTML: '', textContent: '', isConnected: true});
    return nodes.get(id);
  };
  const posts = [];
  const context = {API: '/pi/api', isk: String, esc: String, $: node, document: {getElementById: node},
    AC: {post: async (url, body) => { posts.push({url, body}); return extra.reply; }}, ...extra};
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf(start), source.indexOf(end)), context);
  return {context, node, posts};
}

test('the yield range is worked out only when the pilot asks for it', async () => {
  const render = readFileSync(path.join(__dirname, '../src/astracore/static/js/plan-render.js'), 'utf8');
  const {context, node, posts} = lazyPage(render, 'function fillYieldBand', "document.addEventListener('click'",
    {reply: {rows: [{factor: 0.5, isk_per_day: 10}, {factor: 2, isk_per_day: 40}]}});
  context.fillYieldBand({effort: 100});
  assert.match(node('yieldband').innerHTML, /Show the range/);
  assert.equal(posts.length, 0);
  await node('yieldband-show').onclick();
  assert.equal(posts[0].url, '/pi/api/sensitivity');
  assert.equal(posts[0].body.base.effort, 100);
  assert.equal(node('yieldband').textContent, 'At 0.5× the yield this plan makes 10/day, at 2× the yield this plan makes 40/day.');
});

test('a yield at which nothing pays for its trips says so, never a bare 0/day', async () => {
  const render = readFileSync(path.join(__dirname, '../src/astracore/static/js/plan-render.js'), 'utf8');
  const {context, node} = lazyPage(render, 'function fillYieldBand', "document.addEventListener('click'",
    {reply: {rows: [{factor: 0.5, isk_per_day: 0, colonies: 0}, {factor: 2, isk_per_day: 40, colonies: 3}]}});
  context.fillYieldBand({});
  await node('yieldband-show').onclick();
  assert.equal(node('yieldband').textContent, 'At 0.5× the yield no colony earns the time its trips take, so the plan places none, ' +
    'at 2× the yield this plan makes 40/day.');
});

test('the advanced view compares the three goals only once asked, then keeps them current', async () => {
  const planner = readFileSync(path.join(__dirname, '../src/astracore/modules/pi/templates/pi/planner.html'), 'utf8') + readFileSync(path.join(__dirname, '../src/astracore/static/js/planner.js'), 'utf8');
  const {context, node, posts} = lazyPage(planner, 'let altSeq = 0;', 'function markAlt()',
    {reply: [], markAlt() {}});
  context.document.querySelectorAll = () => [];
  await context.loadAlts({effort: 50});
  assert.match(node('alts-note').innerHTML, /Compare the three goals/);
  assert.equal(posts.length, 0);
  await node('alts-show').onclick();
  assert.equal(posts.length, 1);
  await context.loadAlts({effort: 100});              // a later settings change: compared straight away
  assert.equal(posts.length, 2);
  assert.equal(posts[1].body.base.effort, 100);
});

test('selling names the staging pickup when the courier picks up a few jumps away', () => {
  const {context} = wizard([]);
  context.SELL_COVERAGE = {courier: true, stage: {pickup: 'R-ARKN', jumps: 8, provider: 'Humpback'}};
  const selling = {id: 'sell', match: () => null,
                   options: ['nohaul', 'courier', 'self', 'orders'].map(id => ({id, blurb: 'Plain.'}))};
  const options = Array.from(context.stepOptions(selling));
  assert.deepEqual(options.map(option => option.id), ['courier', 'self', 'orders']);
  const courier = options.find(option => option.id === 'courier');
  assert.match(courier.blurb, /^Stage at R-ARKN \(8 jumps\), then Humpback courier to Jita \/ Amarr\. Plain\./);
  assert.match(options.find(option => option.id === 'orders').blurb, /^Stage at R-ARKN/);
  assert.equal(options.find(option => option.id === 'self').blurb, 'Plain.');
  assert.equal(context.stageText({pickup: 'X', jumps: 1, provider: 'courier'}), 'Stage at X (1 jump), then the courier');
});

test('selling only offers routes available from the anchored home', () => {
  const {context} = wizard([]);
  context.st.auto_area = false;
  context.answered = new Set(['sell']);
  const selling = {id: 'sell', match: () => null, options: ['nohaul', 'courier', 'self', 'orders'].map(id => ({id}))};
  assert.deepEqual(Array.from(context.stepOptions(selling), option => option.id), ['self']);
  vm.runInContext(guide.slice(guide.indexOf('function needsOwnTrip()'), guide.indexOf('function ownTripNoteHTML')), context);
  assert.equal(context.needsOwnTrip(), true);
  assert.equal(context.compareBase().use_self_haul, undefined);
});

// #379: hauling yourself with bought inputs is shown next to own production only, with the Buying answer kept.
test('selling splits the own trip into own production only and with bought inputs when Buying buys', () => {
  const {context} = wizard([]);
  context.SELL_COVERAGE = {courier: true};
  context.SELL = {self: {use_self_haul: true}};
  context.saved = {buy_inputs: true, input_budget_isk: 5e9};
  const selling = {id: 'sell', match: () => null,
    options: [{id: 'courier', patch: {use_jita: true}}, {id: 'self', patch: {use_self_haul: true}}]};
  // Selling comes before Buying (#425): until Buying is answered, its saved default splits nothing.
  assert.deepEqual(Array.from(context.stepOptions(selling), o => o.id), ['courier', 'self']);
  context.answered.add('buy');
  const options = context.stepOptions(selling);
  assert.deepEqual(Array.from(options, o => o.id), ['courier', 'self_own', 'self']);
  const byId = Object.fromEntries(options.map(o => [o.id, o]));
  assert.equal(byId.self_own.patch.buy_inputs, false);
  assert.equal(byId.self_own.patch.use_self_haul, true);
  assert.equal(byId.self.patch.buy_inputs, true);
  assert.equal(byId.self.patch.input_budget_isk, 5e9);
  assert.equal(byId.courier.patch.buy_inputs, true);      // picking it after "own production only" restores Buying
  assert.match(byId.self_own.label, /own production only/);
  assert.match(byId.self.label, /with bought inputs/);
  assert.ok(options.length <= 6);                         // routes.WHATIF_OPTIONS

  context.saved = {buy_inputs: false};                    // Buying is own production already: one own trip
  assert.deepEqual(Array.from(context.stepOptions({...selling, allOptions: undefined}), o => o.id), ['courier', 'self']);
});

// #390: couriers bring bought inputs in too, so the courier answer the pilot uses gets its own-production card.
test('selling adds own production only next to the courier answer in use when Buying buys', () => {
  const {context} = wizard([]);
  context.SELL_COVERAGE = {courier: true, local: true, buyback: true};
  context.SELL = {courier: {use_jita: true, use_sell_orders: false, use_self_haul: false},
                  self: {use_jita: true, use_self_haul: true},
                  orders: {use_jita: true, use_sell_orders: true, use_self_haul: false}};
  context.saved = {buy_inputs: true, input_budget_isk: 5e9};
  context.answered.add('buy');
  const selling = {id: 'sell', match: () => null, options: [
    {id: 'nohaul', label: 'Home', patch: {use_local: true}}, {id: 'buyback', label: 'Buyback', patch: {use_buyback: true}},
    {id: 'courier', label: 'Courier to Jita / Amarr', patch: context.SELL.courier},
    {id: 'self', label: 'Own trip', patch: context.SELL.self},
    {id: 'orders', label: 'Courier and list sell orders', patch: context.SELL.orders}]};
  Object.assign(context.st, {use_jita: true, use_sell_orders: true, use_self_haul: false});
  let options = context.stepOptions(selling);
  assert.deepEqual(Array.from(options, o => o.id), ['nohaul', 'buyback', 'courier', 'self_own', 'self', 'orders', 'courier_own']);
  assert.ok(options.length <= 7);                         // routes.WHATIF_OPTIONS
  let own = options.find(o => o.id === 'courier_own');
  assert.equal(own.label, 'Courier and list sell orders, own production only');
  assert.equal(own.patch.use_sell_orders, true);
  assert.equal(own.patch.buy_inputs, false);
  assert.equal(own.patch.input_budget_isk, 0);
  assert.equal(options.find(o => o.id === 'orders').patch.buy_inputs, true);

  context.st.use_sell_orders = false;                     // selling to buy orders: the card follows that answer
  options = context.stepOptions({...selling, allOptions: undefined});
  assert.deepEqual(Array.from(options, o => o.id).slice(2, 4), ['courier', 'courier_own']);
  own = options.find(o => o.id === 'courier_own');
  assert.equal(own.label, 'Courier to Jita / Amarr, own production only');
  assert.equal(own.patch.use_sell_orders, false);

  context.saved = {buy_inputs: false};                    // own production already: no extra card
  assert.ok(!context.stepOptions({...selling, allOptions: undefined}).some(o => o.id === 'courier_own'));
});

test('automatic Area with no productive selling route offers an explicit own-haul preview', async () => {
  const {context, steps, release} = wizard([
    {card: {id: 1, error: 'No productive PI plan fits', error_steps: ['area', 'sell']}},
    {card: {id: 3, error: 'No productive PI plan fits', error_steps: ['area', 'sell']}},
  ]);
  const nodes = {};
  context.$ = id => nodes[id] ||= {innerHTML: '', textContent: ''};
  context.st.auto_area = true;
  context.PLANNABLE = 1;
  context.SELL = {self: {use_self_haul: true, use_local: false, use_jita: true, use_amarr: true}};
  const area = {...steps[0], id: 'area', isArea: true};
  const loading = context.load(area);
  release();
  await loading;
  assert.match(nodes.advice.innerHTML, /Preview with my own hauling/);
  assert.match(nodes.advice.innerHTML, /Journey time, fuel and loss risk are not priced/);
  assert.equal(context.st.use_self_haul, undefined);
  let recomputed = false;
  context.load = () => { recomputed = true; };
  nodes['preview-area-self-haul'].onclick();
  assert.equal(context.st.use_self_haul, true);
  assert.equal(context.st.area_self_haul_preview, true);
  assert.equal(recomputed, true);
});


test('Area never offers hauling as a fix for unusable templates or missing market data', async () => {
  for (const [plannable, steps] of [[0, ['area', 'sell']], [1, []]]) {
    const fixture = wizard([1, 3].map(id => ({card: {id, error: 'Not ready', error_steps: steps}})));
    const {context, release} = fixture;
    const nodes = {};
    context.$ = id => nodes[id] ||= {innerHTML: '', textContent: ''};
    context.st.auto_area = true;
    context.PLANNABLE = plannable;
    const loading = context.load({...fixture.steps[0], id: 'area', isArea: true});
    release();
    await loading;
    assert.doesNotMatch(nodes.advice?.innerHTML || '', /Preview with my own hauling/);
  }
});

test('stale cards (#452): the question is answered at "ready"; refreshed cards replace them afterwards', async () => {
  const {context, steps, painted, chosen, release} = wizard([
    {card: {id: 3, totals: {isk_per_day: 1}, stale: true, refreshing: true, priced_at: 1}},
    {card: {id: 1, totals: {isk_per_day: 2}, stale: true, refreshing: true, priced_at: 1}},
    {ready: true},
    {card: {id: 3, totals: {isk_per_day: 5}}},
  ]);
  const loading = context.load(steps[0]);
  release();
  await loading;
  assert.deepEqual(chosen, [3]);                              // suggested once every card was in, at "ready"
  assert.equal(context.complete.cycle, true);
  assert.equal(context.results.cycle[3].totals.isk_per_day, 5);   // the refreshed card replaced the stale one
  assert.ok(!context.results.cycle[3].stale && context.results.cycle[1].stale);
  assert.equal(painted.at(-1), '["1","3"] done');
});
