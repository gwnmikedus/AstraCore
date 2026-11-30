// #409: an answer the Selling suggestion leaves out says why on its own card (unverified regional buyer, order
// range and access; own hauling, with a known or an estimated trip time), and the advice names a higher one.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');
const FLOW = require('../src/astracore/static/js/guide-flow.js');

const guide = readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
const known = {hub: 'Jita', jumps: 12, estimated: false, minutes_per_trip: 48};
const estimate = {hub: 'Amarr', jumps: null, estimated: true, minutes_per_trip: 60};

test('an answer that can be suggested has no exclusion reason', () => {
  assert.equal(FLOW.exclusionReason({totals: {}}), null);
  assert.equal(FLOW.exclusionReason({error: 'No plan', self_haul: true}), null);
  assert.equal(FLOW.exclusionReason(null), null);
});

test('a regional home-market answer names the buyer, order range and access it cannot verify', () => {
  const why = FLOW.exclusionReason({home_sale_unverified: true}, {homeMarket: 'Fictional Region'});
  assert.deepEqual(Array.from(why.keys), ['regional']);
  assert.match(why.text, /^Not suggested: it sells into regional buy orders in Fictional Region whose/);
  assert.match(why.text, /whose buyers, range and access AstraCore can’t verify/);
});

test('own hauling says whether its trip time is known, estimated or missing', () => {
  const policy = FLOW.exclusionReason({self_haul: true, self_haul_trip: known});
  assert.deepEqual(Array.from(policy.keys), ['policy']);
  assert.match(policy.text, /never suggests hauling yourself, because fuel and loss risk are not priced\. Your time does include the trip \(12 jumps to Jita\)\.$/);
  assert.match(FLOW.exclusionReason({self_haul: true, self_haul_trip: {...known, jumps: 1}}).text, /\(1 jump to Jita\)/);

  const guess = FLOW.exclusionReason({self_haul: true, self_haul_trip: estimate});
  assert.deepEqual(Array.from(guess.keys), ['trip_estimate']);
  assert.match(guess.text, /the trip to Amarr is an estimate \(about 60 min per round trip, the gate distance isn’t known\)/);
  // Same route, same answer: only the trip-time evidence changes the reason.
  assert.notEqual(policy.text, guess.text);

  const missing = FLOW.exclusionReason({self_haul: true});
  assert.deepEqual(Array.from(missing.keys), ['trip_unknown']);
  assert.match(missing.text, /whose time isn’t known for this plan/);
});

test('a jump freighter trip names its cyno jumps and what it leaves unpriced (#427)', () => {
  const jump = {hub: 'Jita', jumps: 40, estimated: false, minutes_per_trip: 77, ship: 'jump', anyway: false,
    hubs: [{hub: 'Jita', cyno_jumps: 5, gate_jumps: 4}]};
  const why = FLOW.exclusionReason({self_haul: true, self_haul_trip: jump});
  assert.deepEqual(Array.from(why.keys), ['policy']);
  assert.match(why.text, /because your cyno alt, jump fatigue and loss risk are not priced\. Your time does include the trip \(5 cyno jumps and 4 gates to Jita\)\.$/);
  const flown = FLOW.exclusionReason({self_haul: true, self_haul_trip: {...jump, anyway: true}});
  assert.match(flown.text, /You fly there anyway, so the trip \(5 cyno jumps and 4 gates to Jita\) isn’t charged\.$/);
  const guess = FLOW.exclusionReason({self_haul: true, self_haul_trip: {...jump, estimated: true,
    hubs: [{hub: 'Jita', cyno_jumps: 5, gate_jumps: 4, estimated: true}]}});
  assert.deepEqual(Array.from(guess.keys), ['trip_estimate']);
  assert.match(guess.text, /about 77 min per round trip, the star map isn’t loaded yet/);
});

test('a trip to each hub names both hubs and their jumps (#432)', () => {
  const both = {hub: 'Amarr', jumps: 33, estimated: false, minutes_per_trip: 128,
    hubs: [{hub: 'Jita', jumps: 42, out_m3: 24444, in_m3: 0}, {hub: 'Amarr', jumps: 33, out_m3: 0, in_m3: 183622}]};
  assert.match(FLOW.exclusionReason({self_haul: true, self_haul_trip: both}).text,
    /Your time does include the trip \(42 jumps to Jita and 33 jumps to Amarr\)\.$/);
  const guess = FLOW.exclusionReason({self_haul: true, self_haul_trip: {...both, jumps: null, estimated: true}});
  assert.match(guess.text, /the trip to Jita and Amarr is an estimate/);
});

test('every reason is listed, and a higher figure says it earns more than the suggestion', () => {
  const why = FLOW.exclusionReason({self_haul: true, self_haul_trip: estimate, home_sale_unverified: true},
    {higherThan: 'Courier to Jita / Amarr'});
  assert.deepEqual(Array.from(why.keys), ['regional', 'trip_estimate']);
  assert.match(why.text, /^Earns more than Courier to Jita \/ Amarr, but not suggested: it sells into regional buy orders/);
  assert.match(why.text, /\. Also, the trip to Amarr is an estimate/);
});

// ---- the wizard: the one-system audit case (self-haul 146.4M/day, courier 128.4M/day suggested) ----
function wizard(trip) {
  const ctx = {
    results: {}, value: (step, r) => r.income, loginMinutes: () => null, tripMinutes: (o, r) => r.minutes, iskPerHour: () => 0, iskRound: v => `${Math.round(v / 1e6)}M`, goalLabel: () => 'Maximum ISK',
    optOf: (step, id) => step.options.find(o => o.id === id), esc: v => String(v).replace(/</g, '&lt;'),
    AC: {icon: () => '', aboutSame: (a, b) => Math.abs(a - b) < 1e6}, FLOW, HOME_MARKET: 'Fictional Region',
    cannotChangeHTML: () => '', isk: v => `${v / 1e6}M`, duration: String, m3: String,
  };
  vm.createContext(ctx);
  vm.runInContext(guide.slice(guide.indexOf('const net ='), guide.indexOf('// ---- question route')), ctx);
  vm.runInContext(guide.slice(guide.indexOf('function advice('), guide.indexOf('// ---- Area step')), ctx);
  vm.runInContext(guide.slice(guide.indexOf('// An answer the suggestion leaves out'), guide.indexOf('// Own trip figures')), ctx);
  const step = {id: 'sell', options: [{id: 'courier', label: 'Courier to Jita / Amarr'}, {id: 'self', label: 'Haul to Jita / Amarr myself'},
    {id: 'nohaul', label: 'Home-market estimate'}]};
  const totals = {m3_per_week: 1000, systems: 1, factories: 1, capital_isk: 0};
  ctx.results.sell = {
    courier: {income: 128.4e6, minutes: 82, totals},
    self: {income: 146.4e6, minutes: 82, totals, self_haul: true, self_haul_trip: trip},
    nohaul: {income: 96.6e6, minutes: 82, totals, home_sale_unverified: true},
  };
  return {ctx, step};
}

for (const [name, trip, reason] of [['known', known, /12 jumps to Jita/], ['unknown', estimate, /gate distance isn’t known/]]) {
  test(`the higher self-haul card says why courier is suggested instead (trip time ${name})`, () => {
    const {ctx, step} = wizard(trip);
    const rec = ctx.recommend(step);
    assert.equal(rec, 'courier');
    const self = ctx.exclusionNoteHTML(step, step.options[1], ctx.results.sell.self, ctx.results.sell, rec);
    assert.match(self, /class="help-line not-suggested"/);
    assert.match(self, /Earns more than Courier to Jita \/ Amarr, but not suggested/);
    assert.match(self, reason);
    // The lower regional card has its own reason, without claiming it earns more.
    const home = ctx.exclusionNoteHTML(step, step.options[2], ctx.results.sell.nohaul, ctx.results.sell, rec);
    assert.match(home, /^<p[^>]*data-reasons="regional"/);
    assert.match(home, /Not suggested: .*range and access AstraCore can’t verify/);
    // Before every card is in there is no suggestion to compare with, but the reason still shows.
    assert.match(ctx.exclusionNoteHTML(step, step.options[1], ctx.results.sell.self, ctx.results.sell, null), /^<p[^>]*>.?\s*Not suggested/);
    // The advice under the cards names the higher answer and points to its card for the reason.
    const advice = ctx.advice(step, rec, rec);
    assert.match(advice, /<b>Haul to Jita \/ Amarr myself<\/b> shows more ISK but isn't suggested: its card says why\./);
    assert.doesNotMatch(advice, reason);   // the reason is on the card, said once
  });
}

test('a suggestion that already earns the most mentions no excluded answer', () => {
  const {ctx, step} = wizard(known);
  ctx.results.sell.self.income = 100e6;
  assert.equal(ctx.recommend(step), 'courier');
  assert.doesNotMatch(ctx.advice(step, 'courier', 'courier'), /isn't suggested/);
  assert.match(ctx.exclusionNoteHTML(step, step.options[1], ctx.results.sell.self, ctx.results.sell, 'courier'), /Not suggested: AstraCore never suggests/);
});
