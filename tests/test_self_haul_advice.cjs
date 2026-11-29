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

// #448: an own-trip answer whose trip doesn't pay hauls nothing and earns 0, but it is still never the suggestion,
// and its card says why.
test('an own-trip answer that makes no trip is never suggested and says why', () => {
  const {ctx} = fixture();
  const step = {id: 'sell', options: [{id: 'courier', patch: {use_self_haul: false}}, {id: 'self', patch: {use_self_haul: true}}]};
  ctx.results.sell = {courier: {income: 22e6, minutes: 187}, self: {income: 0, minutes: 5, self_haul: false}};
  assert.equal(ctx.recommend(step), 'courier');
  const card = guide.slice(guide.indexOf('function noTripNoteHTML'), guide.indexOf('// Products step: a card planned'));
  vm.runInContext(card, ctx);
  assert.match(ctx.noTripNoteHTML(step.options[1], {self_haul: false}), /one trip to the hub costs more .* than this cargo earns there/);
  assert.equal(ctx.noTripNoteHTML(step.options[1], {self_haul: true, self_haul_trip: {}}), '');
  assert.equal(ctx.noTripNoteHTML(step.options[0], {self_haul: false}), '');
});

test('a manually chosen self-haul answer explains missing trip cost instead of claiming it is worth it', () => {
  const {ctx, step} = fixture();
  const html = ctx.advice(step, 'courier', 'self');
  assert.match(html, /exclude loss risk, and fuel unless you haul in a jump freighter/);
  assert.match(html, /includes the trip itself \(the jumps to the hub and back/);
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

const plain = html => html.replace(/<[^>]+>/g, '');
test('a self-haul card shows the cargo per trip and warns past a freighter load', () => {
  const ctx = cardFixture();
  const trip = {trip_m3: 955000, trips: 3, every_days: 7, over_capacity: true, inputs_dominate: false, bought_share: 0.1};
  assert.match(plain(ctx.tripRow(trip)[1]), /955000 m3 · 3 loads/);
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

// #389: the card says how far the hub is, or that the trip time is an estimate when the distance isn't known.
test('a self-haul card shows the jumps to the hub, or a labelled estimate', () => {
  const ctx = cardFixture();
  const row = ctx.hubRow({trip_m3: 12000, trips: 1, hub: 'Jita', jumps: 43, minutes_per_trip: 144});
  assert.deepEqual([row[0], plain(row[1])], ['!Trip to hub', 'Jita · 43 jumps']);
  const estimate = ctx.hubRow({trip_m3: 12000, trips: 2, hub: 'Amarr', jumps: null, minutes_per_trip: 60})[1];
  assert.equal(plain(estimate), 'Amarr · ≈ 60 min (estimate)');
  // #411: it wraps between its parts only, never inside "≈ 60 min" or the hub's name.
  assert.equal(estimate, '<span class="nw">Amarr</span> · <span class="nw">≈ 60 min</span> <span class="nw">(estimate)</span>');
  assert.equal(ctx.hubRow({trip_m3: 12000, trips: 1}), null);      // saved before the distance was known
});

// #432: selling in Jita and buying in Amarr is a trip to each hub: the card names both with their own cargo and
// distance, and only a hub whose cargo is past a load says "loads".
test('a self-haul card names each hub trip with its own cargo and jumps', () => {
  const ctx = cardFixture();
  const trip = {trip_m3: 183622, trips: 2, every_days: 7, over_capacity: false, hub: 'Amarr', jumps: 33, minutes_per_trip: 123,
    hubs: [{hub: 'Jita', jumps: 42, out_m3: 24444, in_m3: 0, trips: 1, minutes_per_trip: 141},
           {hub: 'Amarr', jumps: 33, out_m3: 0, in_m3: 183622, trips: 1, minutes_per_trip: 114}]};
  assert.equal(plain(ctx.tripRow(trip)[1]), 'Jita 24444 m3 · Amarr 183622 m3');
  assert.doesNotMatch(ctx.tripRow(trip)[1], /loads/);
  assert.deepEqual([ctx.hubRow(trip)[0], plain(ctx.hubRow(trip)[1])], ['!Trips to hubs', 'Jita 42 jumps · Amarr 33 jumps']);
  const full = {...trip, trips: 3, over_capacity: true, hubs: [trip.hubs[0], {...trip.hubs[1], in_m3: 700000, trips: 2}]};
  assert.equal(plain(ctx.tripRow(full)[1]), 'Jita 24444 m3 · Amarr 700000 m3 (2 loads)');
  assert.equal(plain(ctx.tripWarningHTML(full)), '! Amarr: about 700000 m3 every 7 days, 2 freighter loads.');
});

// #390: a courier card shows the fullest leg per batch and warns per leg past the route's maximum per contract.
test('a courier card shows m³ per batch and warns for each leg that needs several contracts', () => {
  const ctx = cardFixture();
  const sent = {trip_m3: 704000, contracts: 4, every_days: 7, over_capacity: true, inputs_dominate: true, bought_share: 0.86,
    legs: [{from: 'PICKUP', to: 'Jita', m3: 20000, max_m3: 60000, contracts: 1},
           {from: 'Jita', to: 'PICKUP', m3: 704000, max_m3: 340000, contracts: 3}]};
  // #411: the card's count covers all legs, the warning's count one leg; each says so.
  const row = ctx.courierRow(sent);
  assert.deepEqual([row[0], plain(row[1])], ['!Courier / batch', '704000 m3 · 4 contracts on all legs']);
  assert.equal(row[1], '<span class="nw">704000 m3</span> · <span class="nw">4 contracts</span> <span class="nw">on all legs</span>');
  const html = ctx.tripWarningHTML(sent);
  assert.match(html, /Jita → PICKUP: about 704000 m3 every 7 days, at most 340000 m3 per contract \(3 contracts on this leg\)/);
  assert.doesNotMatch(html, /PICKUP → Jita|freighter/);
  assert.match(html, /86% of what the products sell for/);
  const fits = {...sent, contracts: 2, over_capacity: false, inputs_dominate: false,
    legs: sent.legs.map(l => ({...l, contracts: 1}))};
  assert.doesNotMatch(ctx.courierRow(fits)[1], /contracts/);
  assert.equal(ctx.tripWarningHTML(fits), '');
});
