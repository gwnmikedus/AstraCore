const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const guide = fs.readFileSync('src/astracore/static/js/guide.js', 'utf8');

function fixture() {
  const ctx = {
    results: {}, value: (step, result) => result.income,
    minutesPerWeek: (option, result) => result.minutes,
    iskPerHour: () => 90e6, optOf: (step, id) => step.options.find(o => o.id === id),
    esc: String, AC: {icon: () => ''},
    cannotChangeHTML: () => '',   // Products and Buying only (tests/test_market_access.cjs)
  };
  vm.createContext(ctx);
  vm.runInContext(guide.slice(guide.indexOf('const net ='), guide.indexOf('// ---- what is a difference')), ctx);
  vm.runInContext(guide.slice(guide.indexOf('function advice('), guide.indexOf('// ---- Area step')), ctx);
  const step = {id: 'sell', options: [{id: 'courier'}, {id: 'self'}]};
  ctx.results.sell = {
    courier: {income: 100e6, minutes: 120},
    self: {income: 120e6, minutes: 115, self_haul: true},
  };
  return {ctx, step};
}

test('unknown journey costs cannot make self-haul the effort-adjusted suggestion', () => {
  const {ctx, step} = fixture();
  assert.equal(ctx.recommend(step), 'courier');
  ctx.iskPerHour = () => 0;
  assert.equal(ctx.recommend(step), 'courier');
});

test('a manually chosen self-haul answer explains missing trip cost instead of claiming it is worth it', () => {
  const {ctx, step} = fixture();
  const html = ctx.advice(step, 'courier', 'self');
  assert.match(html, /exclude your journey time, fuel and loss risk/);
  assert.match(html, /colony upkeep only/);
  assert.doesNotMatch(html, /worth it|suggest|extra effort/);
});

test('no priced alternatives means no automatic suggestion, while self-haul remains selectable', () => {
  const {ctx, step} = fixture();
  ctx.results.sell.courier = {error: 'No courier available'};
  assert.equal(ctx.recommend(step), null);
  assert.match(ctx.advice(step, null, 'self'), /compare the extra trip yourself/);
  assert.equal(step.options.length, 2);
});

test('an alternative that also needs self-haul is excluded even under another answer label', () => {
  const {ctx, step} = fixture();
  ctx.results.sell.courier.self_haul = true;
  assert.equal(ctx.recommend(step), null);
});

test('regional home estimates cannot justify an automatic effort recommendation', () => {
  const {ctx, step} = fixture();
  ctx.results.sell.self = {income: 200e6, minutes: 1, home_sale_unverified: true};
  assert.equal(ctx.recommend(step), 'courier');
  const html = ctx.advice(step, 'courier', 'self');
  assert.match(html, /buy-order range and access/);
  assert.doesNotMatch(html, /worth it|suggest/);
  ctx.results.sell.courier.home_sale_unverified = true;
  assert.equal(ctx.recommend(step), null);
  assert.equal(step.options.length, 2);
});
