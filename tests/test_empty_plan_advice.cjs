const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const guide = fs.readFileSync('src/astracore/static/js/guide.js', 'utf8');

// A pilot who values an hour at 200M ISK: on the courier route no colony earns its time, so its plan places nothing.
// "0 ISK for 5 minutes" then loses the least to time cost, but an empty plan is never the suggestion.
function fixture(hour = 90e6) {
  const ctx = {
    results: {}, value: (step, r) => r.totals.isk_per_day,
    loginMinutes: () => null, tripMinutes: (o, r) => r.minutes, iskPerHour: () => hour, iskRound: v => `${Math.round(v / 1e6)}M`, goalLabel: () => 'Set and forget',
    optOf: (step, id) => step.options.find(o => o.id === id),
    isk: v => `${v / 1e6}M`, esc: String, AC: {icon: () => ''}, cannotChangeHTML: () => '',
  };
  vm.createContext(ctx);
  vm.runInContext(guide.slice(guide.indexOf('const net ='), guide.indexOf('// ---- what is a difference')) + ';globalThis.emptyPlan = emptyPlan;', ctx);
  vm.runInContext(guide.slice(guide.indexOf('function emptyPlanNoteHTML'), guide.indexOf('// Products step: a card planned')), ctx);
  const step = {id: 'sell', options: [
    {id: 'courier', patch: {use_self_haul: false}},
    {id: 'orders', patch: {use_self_haul: false, use_sell_orders: true}},
  ]};
  ctx.results.sell = {
    courier: {totals: {isk_per_day: 0, colonies: 0}, minutes: 5},
    orders: {totals: {isk_per_day: 64e6, colonies: 28}, minutes: 202},
  };
  return {ctx, step};
}

test('a plan that places no colony is never the suggestion', () => {
  const {ctx, step} = fixture();
  assert.equal(ctx.recommend(step), 'orders');
  ctx.results.sell.orders = {totals: {isk_per_day: 0, colonies: 0}, minutes: 5};
  assert.equal(ctx.recommend(step), null);   // nothing to suggest when every answer plans nothing
});

test('a plan with colonies stays suggestible, also when it shows 0 ISK on a selling figure', () => {
  const {ctx, step} = fixture(200e6);
  ctx.results.sell.courier = {totals: {isk_per_day: 0, colonies: 3}, minutes: 5};
  assert.equal(ctx.recommend(step), 'courier');
  ctx.results.sell.courier = {minutes: 5, totals: {isk_per_day: 1}};   // no colony count: not treated as empty
  assert.equal(ctx.emptyPlan(ctx.results.sell.courier), false);
  assert.equal(ctx.emptyPlan({error: 'x'}), false);
});

test('an empty plan\'s card says why, naming the goal and what it asks per extra hour', () => {
  assert.match(fixture().ctx.emptyPlanNoteHTML(), /Plans nothing: no colony on this route earns enough for the trips it adds .* at Set and forget, which asks 90M ISK per extra hour of trips\. Maximum ISK at Goal takes any income\./);
  assert.match(fixture(0).ctx.emptyPlanNoteHTML(), /Plans nothing: no colony on this route earns anything after its costs\./);
  // #534: an own trip names what it costs and what helps, whatever the goal
  assert.match(fixture(0).ctx.emptyPlanNoteHTML({patch: {use_self_haul: true}}), /Plans nothing: your own trip to Jita or Amarr costs more than a batch earns .*Bigger batches/);
});

test('the advice never says an empty plan "shows more ISK"', () => {
  const {ctx, step} = fixture();
  vm.runInContext(guide.slice(guide.indexOf('// ---- what is a difference'), guide.indexOf('// ---- question route')), ctx);
  vm.runInContext(guide.slice(guide.indexOf('function advice('), guide.indexOf('// ---- Area step')), ctx);
  ctx.m3 = String; ctx.duration = String;
  ctx.results.sell.courier.totals.m3_per_week = 0; ctx.results.sell.courier.totals.systems = 0; ctx.results.sell.courier.totals.factories = 0;
  Object.assign(ctx.results.sell.orders.totals, {m3_per_week: 210509, systems: 1, factories: 4});
  assert.doesNotMatch(ctx.advice(step, 'orders', 'orders'), /shows more ISK/);
});
