// Guided Home: markets from the home (#378); the result's "Could another base earn more?" (#393, #425). Fictional geography only.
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
    m3: n => `${n} m³`, API: '/pi/api', URLSearchParams, FLOW, iskPerHour: () => 0, iskRound: v => `${Math.round(v / 1e6)}M`, goalLabel: () => 'Maximum ISK', AC: {icon: () => ''},
    compareBase: () => ({home_system: 'Fictional Home', max_jumps: 8}), ...extra};
  vm.createContext(ctx);
  vm.runInContext(block, ctx);
  return {ctx, node};
}

test('the Home panel names the markets from home; the where-to-run comparison waits for the result (#425)', () => {
  const {ctx} = context();
  const html = ctx.homeReachHTML(DATA);
  assert.match(html, /From Fictional Home/);
  assert.match(html, /Fictional Region regional buy orders/);
  assert.match(html, /Fictional Pickup, 4 jumps from home · Fictional Freight to Jita and Amarr/);
  assert.match(html, /You choose how to sell from here at the next step/);
  assert.doesNotMatch(html, /compare-bases|Where should I run|another base/);
  const alone = ctx.homeReachHTML({...DATA, options: [DATA.options[0]],
    reach: {...DATA.reach, courier: null, trade_hub: {at_hub: false, by_courier: false}}});
  assert.match(alone, /None found near this home/);
  const where = ctx.whereRunHTML(DATA);
  assert.match(where, /Could another base earn more\?/);
  assert.match(where, /Plan every answer above for 4 options side by side: staying at Fictional Home, the best-scoring base in your space \(Fictional Rich\), next to the courier pickup \(Fictional Pickup\) and colonies up to 6 jumps from home/);
  assert.match(where, /id="compare-bases"/);
  assert.equal(ctx.whereRunHTML({...DATA, options: [DATA.options[0]]}), '');
  assert.match(ctx.whereRunHTML({...DATA, options: [DATA.options[0]], notes: ['home_scores_best']}),
    /Fictional Home already scores best in your space within 6 jumps: no other base to compare\./);
});

test('every option shows its trade-offs in plain words, as plans arrive', () => {
  const {ctx} = context();
  const partial = ctx.basesTableHTML(DATA, {stay: card(2e6, 90, {stage_jumps: 4})}, false);
  assert.match(partial, /Stay at Fictional Home/);
  assert.match(partial, /14M a week/);
  assert.match(partial, /1\.5 h a week <small>incl\. the staging trip to the courier \(4 jumps\)<\/small>/);
  assert.match(partial, /12000 m³ a week/);
  assert.match(partial, /Planning…/);
  assert.doesNotMatch(partial, /Most ISK|Recommendation/);
  const done = ctx.basesTableHTML(DATA, {stay: card(2e6, 90, {stage_jumps: 4}), best_area: card(2.1e6, 95),
    courier: card(5e6, 60), wider: {error: 'No usable plan.'}}, true);
  assert.match(done, /Best area in your space/);
  assert.match(done, /Next to the courier pickup/);
  assert.match(done, /Best within 6 jumps of home/);
  assert.match(done, /35M a week <span class="badge">Most ISK<\/span> <small class="ok">\+21M a week<\/small>/);
  assert.match(done, /<small class="ok">about 30 min a week less/);
  // #413: more time is a caution, a small difference stays neutral.
  assert.match(done, /data-option="best_area">[\s\S]*<small class="ok">\+0\.7M a week<\/small>[\s\S]*<small class="warn">about 5 min a week more/);
  assert.match(done, /No usable plan\./);
  assert.match(done, /4 jumps: a move \(clones, assets, jump clone\)/);
  assert.match(done, /No move/);
  assert.match(done, /Same home; longer pickup rounds/);
  assert.match(done, /Fictional Freight picks up here/);
  assert.match(done, /Fictional Freight pickup 4 jumps away/);
  assert.match(done, /Held by Fictional Alliance/);
  assert.match(done, /How sure<\/dt><dd>Medium/);
  assert.match(done, /assumed at 10%/);
  assert.match(done, /Moving to Fictional Pickup earns about \+21M a week for about 30 min a week less, mainly because the courier picks up there, so there’s no 4-jump staging trip/);
  // Staying is the plan on screen; the others each save straight away once every plan is in.
  assert.equal((done.match(/data-use-option=/g) || []).length, 3);
  assert.match(done, /data-option="stay">[\s\S]*Your plan now/);
  assert.match(done, /data-use-option="courier" >Move to Fictional Pickup/);
  assert.match(done, /data-use-option="wider" >Use this range/);
  assert.equal((partial.match(/data-use-option="[a-z_]+" disabled/g) || []).length, 3);
});

test('the recommendation stays home when a move gains too little, and says when the home already scores best', () => {
  const {ctx} = context();
  const html = ctx.basesTableHTML({...DATA, notes: ['home_scores_best']}, {stay: card(10e6, 90), best_area: card(10.5e6, 90),
    courier: card(9e6, 60), wider: card(9e6, 200)}, true);
  assert.match(html, /Stay at Fictional Home\. Best area in your space \(Fictional Rich\) earns only \+3\.5M a week for about the same time: not enough to pay for moving/);
  assert.match(html, /Fictional Home already scores best in the space within 6 jumps/);
});

test('a move saves the new home and asks Selling again; a wider range from the same home plans the result again', async () => {
  const calls = [], homes = [], visits = [];
  const {ctx, node} = context({AbortController: class { abort() {} }, saving: false, saved: {home_system: 'Fictional Home'},
    answered: new Set(['goal', 'cycle', 'home', 'sell', 'area', 'tier', 'buy']), RESULT: 7,
    STEPS: [{id: 'goal'}, {id: 'cycle'}, {id: 'home'}, {id: 'sell'}, {id: 'area'}, {id: 'tier'}, {id: 'buy'}, {id: 'plan'}],
    saveStatus() {}, setHint() {}, go: i => visits.push(i),
    fetch: async url => ({ok: true, json: async () => ({home_system: new URLSearchParams(url.split('?')[1]).get('name'),
      selected_constellations: [1], selling_coverage: {courier: true}})}),
    saveHome: async (data, range, answered, step) => homes.push({home: data.home_system, range, answered: [...answered], step}),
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
  await ctx.useBase(DATA.options[3]);   // same home, wider range: the result is planned again, Selling stays answered
  assert.deepEqual(JSON.parse(JSON.stringify(homes[0])), {home: 'Fictional Home', range: {max_jumps: 6, max_systems: 0},
    answered: ['goal', 'cycle', 'home', 'sell', 'area', 'tier', 'buy'], step: 7});
  await ctx.useBase(DATA.options[2]);   // a move: other markets are in reach, so Selling asks again
  assert.equal(homes[1].home, 'Fictional Pickup');
  assert.equal(homes[1].answered.includes('sell'), false);
  assert.equal(homes[1].step, 3);
  assert.deepEqual(visits, [7, 3]);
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
  assert.match(done, /at least 10% more ISK than staying: a rule of thumb, not a calculation/);
  assert.match(done, /The cost of moving is not counted: hauling your assets, a new jump clone and the trips to get there/);
});
