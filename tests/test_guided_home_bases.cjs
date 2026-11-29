// Guided Home: markets from the home and "Where should I run PI?" (#378, #393). Fictional geography only.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const FLOW = require('../src/astracore/static/js/guide-flow.js');
const source = fs.readFileSync('src/astracore/static/js/guide.js', 'utf8');
const block = source.slice(source.indexOf('// ---- Home: markets'), source.indexOf('function showQuestion('));

const reachOf = (system, courier, local = true) => ({home: system,
  home_market: {label: 'Fictional Region', local, buyback: false},
  courier, trade_hub: {at_hub: false, name: null, by_courier: !!courier}});
const PICKUP = {system: 'Fictional Pickup', jumps: 4, provider: 'Fictional Freight', hubs: ['Jita', 'Amarr']};
const option = (id, system, extra = {}) => ({id, system, max_jumps: 3, max_systems: 3, moves: id !== 'stay' && id !== 'wider',
  patch: {home_system: system, hub_system: system, auto_area: false, max_jumps: extra.max_jumps ?? 3, max_systems: extra.max_systems ?? 3},
  reach: reachOf(system, PICKUP), access: {level: 'check', text: 'Held by Fictional Alliance: check that you may use its customs offices.'},
  jumps_from_home: 0, ...extra});
const DATA = {
  home_system: 'Fictional Home', max_jumps: 3, max_systems: 3, poco_tax_pct: 10, notes: [],
  reach: reachOf('Fictional Home', PICKUP),
  options: [option('stay', 'Fictional Home'),
    option('best_area', 'Fictional Rich', {jumps_from_home: 2}),
    option('courier', 'Fictional Pickup', {jumps_from_home: 4, provider: 'Fictional Freight', best_area: false,
      reach: reachOf('Fictional Pickup', {...PICKUP, jumps: 0})}),
    option('wider', 'Fictional Home', {max_jumps: 6, max_systems: 0})],
};
const card = (isk, minutes, extra = {}) => ({totals: {isk_per_day: isk, m3_per_week: 12000}, facts: {minutes_per_week: minutes,
  uncertainty: {label: 'Medium'}, ...extra}});

function context(extra = {}) {
  const nodes = {};
  const node = id => nodes[id] ||= {id, value: '', hidden: false, innerHTML: '', disabled: false, isConnected: true,
    dataset: {}, focus() {}, insertAdjacentHTML(_, html) { this.innerHTML += html; }, querySelectorAll: () => []};
  const ctx = {$: node, esc: s => String(s).replace(/</g, '&lt;'), isk: n => `${n / 1e6}M`, num: n => String(n),
    m3: n => `${n} m³`, API: '/pi/api', URLSearchParams, FLOW, iskPerHour: () => 0, AC: {icon: () => ''},
    compareBase: () => ({home_system: 'Fictional Home', max_jumps: 8}), ...extra};
  vm.createContext(ctx);
  vm.runInContext(block, ctx);
  return {ctx, node};
}

test('the Home panel names the markets from home and offers the where-to-run comparison', () => {
  const {ctx} = context();
  const html = ctx.homeReachHTML(DATA);
  assert.match(html, /From Fictional Home/);
  assert.match(html, /Fictional Region regional buy orders/);
  assert.match(html, /Fictional Pickup, 4 jumps from home · Fictional Freight to Jita and Amarr/);
  assert.match(html, /Where should I run PI\?/);
  assert.match(html, /4 options side by side: staying at Fictional Home, the best-scoring base in your space \(Fictional Rich\), next to the courier pickup \(Fictional Pickup\) and colonies up to 6 jumps from home/);
  assert.match(html, /id="compare-bases"/);
  const alone = ctx.homeReachHTML({...DATA, options: [DATA.options[0]],
    reach: {...DATA.reach, courier: null, trade_hub: {at_hub: false, by_courier: false}}});
  assert.match(alone, /None found near this home/);
  assert.doesNotMatch(alone, /compare-bases/);
});

test('every option shows its trade-offs in plain words, as plans arrive', () => {
  const {ctx} = context();
  const partial = ctx.basesTableHTML(DATA, {stay: card(2e6, 90, {stage_jumps: 4})}, false);
  assert.match(partial, /Stay at Fictional Home/);
  assert.match(partial, /2M\/day/);
  assert.match(partial, /1\.5 h a week <small>incl\. the staging trip to the courier \(4 jumps\)<\/small>/);
  assert.match(partial, /12000 m³ a week/);
  assert.match(partial, /Planning…/);
  assert.doesNotMatch(partial, /Most ISK|Recommendation/);
  const done = ctx.basesTableHTML(DATA, {stay: card(2e6, 90, {stage_jumps: 4}), best_area: card(2.1e6, 95),
    courier: card(5e6, 60), wider: {error: 'No usable plan.'}}, true);
  assert.match(done, /Best area in your space/);
  assert.match(done, /Next to the courier pickup/);
  assert.match(done, /Best within 6 jumps of home/);
  assert.match(done, /5M\/day <span class="badge">Most ISK<\/span> <small class="ok">\+3M\/day<\/small>/);
  assert.match(done, /<small class="ok">about 30 min a week less/);
  // #413: more time is a caution, a small difference stays neutral.
  assert.match(done, /data-option="best_area">[\s\S]*<small class="ok">\+0\.1M\/day<\/small>[\s\S]*<small class="warn">about 5 min a week more/);
  assert.match(done, /No usable plan\./);
  assert.match(done, /4 jumps: a move \(clones, assets, jump clone\)/);
  assert.match(done, /No move/);
  assert.match(done, /Same home; longer pickup rounds/);
  assert.match(done, /Fictional Freight picks up here/);
  assert.match(done, /Fictional Freight pickup 4 jumps away/);
  assert.match(done, /Held by Fictional Alliance/);
  assert.match(done, /How sure<\/dt><dd>Medium/);
  assert.match(done, /assumed at 10%/);
  assert.match(done, /Moving to Fictional Pickup earns about \+3M\/day for about 30 min a week less, mainly because the courier picks up there, so there’s no 4-jump staging trip/);
  assert.equal((done.match(/data-use-option=/g) || []).length, 4);
});

test('the recommendation stays home when a move gains too little, and says when the home already scores best', () => {
  const {ctx} = context();
  const html = ctx.basesTableHTML({...DATA, notes: ['home_scores_best']}, {stay: card(10e6, 90), best_area: card(10.5e6, 90),
    courier: card(9e6, 60), wider: card(9e6, 200)}, true);
  assert.match(html, /Stay at Fictional Home\. Best area in your space \(Fictional Rich\) earns only \+0\.5M\/day for about the same time: not enough to pay for moving/);
  assert.match(html, /Fictional Home already scores best in the space within 6 jumps/);
});

test('picking an option fills the home and its travel range, and never saves by itself', async () => {
  const calls = [];
  const {ctx, node} = context({AbortController: class { abort() {} },
    AC: {icon: () => '', postStream: async (url, body, opts) => {
      calls.push({url, body});
      for (const o of body.options) opts.onEvent({card: {id: o.id, ...card(1e6, 60)}});
      return {done: true};
    }}});
  vm.runInContext('homeReachSeq = 1', ctx);
  await ctx.compareBases(DATA, 1);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/pi/api/whatif');
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body.options)), DATA.options.map(o => ({id: o.id, patch: o.patch})));
  assert.match(node('bases-result').innerHTML, /Fictional Rich/);
  assert.equal(node('compare-bases').disabled, false);
  ctx.pickBase(DATA.options[3]);
  assert.equal(node('home-system').value, 'Fictional Home');
  assert.deepEqual(JSON.parse(JSON.stringify(vm.runInContext('pendingBase', ctx))),
    {id: 'wider', home_system: 'Fictional Home', max_jumps: 6, max_systems: 0});
  assert.match(ctx.basesTableHTML(DATA, {}, true), /data-option="wider">[\s\S]*Picked\. Press Continue to save it\./);
  // Continue sends the pick's travel range with the home (showHome's submit).
  assert.match(source, /picked \? \{max_jumps: pendingBase\.max_jumps, max_systems: pendingBase\.max_systems\}/);
});

test('cards repeat only what differs from staying, keep their rows while planning, and call the move hurdle a rule of thumb (#412)', () => {
  const {ctx} = context();
  const loading = ctx.basesTableHTML(DATA, {stay: card(2e6, 90)}, false);
  assert.equal((loading.match(/class="muted where-wait">Planning…/g) || []).length, 3);
  const done = ctx.basesTableHTML(DATA, {stay: card(2e6, 90), best_area: card(2.1e6, 95),
    courier: card(5e6, 60), wider: {error: 'No usable plan.'}}, true);
  assert.match(done, /class="muted where-wait">No usable plan\./);
  // The same customs-office text is spelled out once, on the stay card; the others say it is the same.
  assert.equal((done.match(/Held by Fictional Alliance/g) || []).length, 1);
  assert.equal((done.match(/Customs offices<\/dt><dd><span class="muted">Same as staying<\/span>/g) || []).length, 3);
  // Markets differ next to the pickup, so that card names them.
  assert.match(done, /data-option="courier">[\s\S]*Fictional Freight picks up here/);
  assert.match(done, /at least 10% more ISK\/day than staying: a rule of thumb, not a calculation/);
  assert.match(done, /The cost of moving is not counted: hauling your assets, a new jump clone and the trips to get there/);
});
