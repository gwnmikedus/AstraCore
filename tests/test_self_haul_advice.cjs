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
  assert.match(html, /exclude fuel and loss risk/);
  assert.match(html, /estimate of the trip itself/);
  assert.doesNotMatch(html, /worth it|suggest|extra effort/);
});

test('no priced alternatives means no automatic suggestion, while self-haul remains selectable', () => {
  const {ctx, step} = fixture();
  ctx.results.sell.courier = {error: 'No courier available'};
  assert.equal(ctx.recommend(step), null);
  assert.match(ctx.advice(step, null, 'self'), /compare the cargo per trip yourself/);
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

// #379: the card says when one batch needs several freighter loads or the plan mostly resells bought inputs.
function cardFixture() {
  const ctx = {AC: {icon: () => '!'}, m3: v => `${v} m3`, num: String, esc: String};
  vm.createContext(ctx);
  vm.runInContext(guide.slice(guide.indexOf('// Own trip figures on an answer card'), guide.indexOf('// Products step:')), ctx);
  return ctx;
}

test('a self-haul card shows the cargo per trip and warns past a freighter load', () => {
  const ctx = cardFixture();
  const trip = {trip_m3: 955000, trips: 3, every_days: 7, over_capacity: true, inputs_dominate: false, bought_share: 0.1};
  assert.match(ctx.tripRow(trip)[1], /955000 m3 · 3 loads/);
  const html = ctx.tripWarningHTML(trip);
  assert.match(html, /class="trip-warn"/);
  assert.match(html, /3 freighter loads every 7 days/);
  assert.doesNotMatch(html, /resold/);
});

test('a self-haul card warns when bought inputs dominate, and stays quiet for a small own haul', () => {
  const ctx = cardFixture();
  const html = ctx.tripWarningHTML({trip_m3: 12000, trips: 1, every_days: 7, over_capacity: false,
    inputs_dominate: true, bought_share: 0.82});
  assert.match(html, /82% of what the products sell for/);
  assert.doesNotMatch(html, /freighter loads/);
  assert.equal(ctx.tripWarningHTML({trip_m3: 12000, trips: 1, over_capacity: false, inputs_dominate: false}), '');
  assert.equal(ctx.tripWarningHTML(null), '');
  assert.doesNotMatch(ctx.tripRow({trip_m3: 12000, trips: 1})[1], /loads/);
});
