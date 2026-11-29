const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('src/astracore/static/js/guide.js', 'utf8');
const block = source.slice(source.indexOf('// ---- Home: markets'), source.indexOf('function showQuestion('));

const DATA = {
  home_system: 'Fictional Home', max_jumps: 3,
  reach: {home: 'Fictional Home', home_market: {label: 'Fictional Region', local: true, buyback: false},
    courier: {system: 'Fictional Pickup', jumps: 4, provider: 'Fictional Freight', hubs: ['Jita', 'Amarr']},
    trade_hub: {at_hub: false, name: null, by_courier: true}},
  bases: [{system: 'Fictional Home', kind: 'home'},
    {system: 'Fictional Pickup', kind: 'courier', provider: 'Fictional Freight', jumps: 4},
    {system: 'Fictional Rich', kind: 'area', jumps: 2}],
};

function context(extra = {}) {
  const nodes = {};
  const node = id => nodes[id] ||= {id, value: '', hidden: false, innerHTML: '', disabled: false, isConnected: true,
    dataset: {}, focus() {}, insertAdjacentHTML(_, html) { this.innerHTML += html; }, querySelectorAll: () => []};
  const ctx = {$: node, esc: s => String(s).replace(/</g, '&lt;'), isk: n => `${n / 1e6}M`, API: '/pi/api',
    URLSearchParams, compareBase: () => ({home_system: 'Fictional Home', max_jumps: 8}), ...extra};
  vm.createContext(ctx);
  vm.runInContext(block, ctx);
  return {ctx, node};
}

test('the Home panel names the home market, the nearest courier pickup and the trade hub', () => {
  const {ctx} = context();
  const html = ctx.homeReachHTML(DATA);
  assert.match(html, /From Fictional Home/);
  assert.match(html, /Fictional Region regional buy orders/);
  assert.match(html, /Fictional Pickup, 4 jumps from home · Fictional Freight to Jita and Amarr/);
  assert.match(html, /by courier from Fictional Pickup/);
  assert.match(html, /2 other bases/);
  assert.match(html, /id="compare-bases"/);
  const alone = ctx.homeReachHTML({...DATA, bases: [DATA.bases[0]],
    reach: {...DATA.reach, courier: null, trade_hub: {at_hub: false, by_courier: false}}});
  assert.match(alone, /None found near this home/);
  assert.match(alone, /only if you haul yourself/);
  assert.doesNotMatch(alone, /compare-bases/);
});

test('the base table shows plans as they arrive and never picks a base for the pilot', () => {
  const {ctx} = context();
  const partial = ctx.basesTableHTML(DATA, {'Fictional Home': {totals: {isk_per_day: 2e6}, facts: {minutes_per_week: 90}}}, false);
  assert.match(partial, /2M\/day/);
  assert.match(partial, /1\.5 h/);
  assert.match(partial, /Planning…/);
  assert.doesNotMatch(partial, /Most ISK/);
  const done = ctx.basesTableHTML(DATA, {
    'Fictional Home': {totals: {isk_per_day: 2e6}, facts: {minutes_per_week: 90}},
    'Fictional Pickup': {totals: {isk_per_day: 5e6}, facts: {minutes_per_week: 120}},
    'Fictional Rich': {error: 'No usable plan.'}}, true);
  assert.match(done, /5M\/day <span class="badge">Most ISK<\/span>/);
  assert.match(done, /No usable plan\./);
  assert.match(done, /within 3 jumps of each base/);
  assert.equal((done.match(/data-use-base=/g) || []).length, 2);   // every base except the current home
  assert.doesNotMatch(done, /data-use-base="Fictional Home"/);
});

test('Compare bases plans every base as its own home with the guided travel range', async () => {
  const calls = [];
  const {ctx, node} = context({AbortController: class { abort() {} },
    AC: {postStream: async (url, body, opts) => {
      calls.push({url, body});
      for (const b of body.options) opts.onEvent({card: {id: b.id, totals: {isk_per_day: 1e6}, facts: {minutes_per_week: 60}}});
      return {done: true};
    }}});
  vm.runInContext('homeReachSeq = 1', ctx);
  await ctx.compareBases(DATA, 1);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/pi/api/whatif');
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body.options.map(o => o.patch))), DATA.bases.map(b =>
    ({home_system: b.system, hub_system: b.system, auto_area: false, max_jumps: 3})));
  assert.match(node('bases-result').innerHTML, /Fictional Rich/);
  assert.equal(node('compare-bases').disabled, false);
});
