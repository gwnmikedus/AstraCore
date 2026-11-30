// "Worth your time?" on the plan result (#497): a plan's trips and what they earn an hour, against what the pilot
// makes elsewhere. Fictional figures only.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const guide = readFileSync('src/astracore/static/js/guide.js', 'utf8');
const code = guide.slice(guide.indexOf('function worthHTML(res)'), guide.indexOf('function showWorth(res)'));

function worth(res, rate, goal = 'balanced', extra = {}) {
  const context = {st: {compare_isk_hour: rate, ...extra}, goalId: () => goal, esc: String, isk: v => `${Math.round(v / 1e6)}M`,
    iskRound: v => `${Math.round(v / 1e6)}M`, duration: m => `${m} min`,
    AC: {icon: () => '', hourlyIsk: (week, min) => min > 0 ? week / (min / 60) : null}};
  vm.createContext(context);
  vm.runInContext(code + ';this.out = worthHTML(RES);', Object.assign(context, {RES: res}));
  return context.out;
}
const PLAN = {totals: {isk_per_week: 140e6}, facts: {minutes_on_trips: 40, minutes_in_logins: 50}};

test('a plan shows its trips, what they earn an hour and the restarts that fit in logins', () => {
  const html = worth(PLAN, 0);
  assert.match(html, /140M ISK a week for 40 min of trips/);
  assert.match(html, /about <b>210M ISK an hour of trips<\/b>/);
  assert.match(html, /Plus 50 min of restarts and logins, from anywhere/);
  assert.doesNotMatch(html, /Worth it/);                    // nothing to compare with yet
});

test('trips that earn less than your own rate are worth it in spare time only', () => {
  const html = worth(PLAN, 250e6);
  assert.match(html, /Worth it in spare time, not instead of that\./);
  assert.match(html, /less than the 250M ISK an hour you make elsewhere/);
  assert.match(html, /Set and forget at Goal asks the fewest trips/);
  assert.doesNotMatch(worth(PLAN, 250e6, 'passive'), /Set and forget at Goal/);   // already the fewest
  assert.match(html, /value="250"/);
});

test('trips that earn more than your own rate are worth it outright', () => {
  assert.match(worth(PLAN, 40e6), /<b>Worth it\.<\/b> Its trips earn more than the 40M ISK an hour/);
});

test('no verdict without trips or income', () => {
  assert.equal(worth({totals: {isk_per_week: 0}, facts: {minutes_on_trips: 40}}, 40e6), '');
  assert.equal(worth({totals: {isk_per_week: 1e6}, facts: {}}, 40e6), '');
});

test('out in the travel range anyway: the flying is not in the trips, and it says so', () => {
  const html = worth(PLAN, 0, 'balanced', {rounds_anyway: true});
  assert.match(html, /of trips \(customs-office pickups, hauling and restocks\)/);
  assert.match(html, /Flying through your travel range isn’t in it: you’re out there anyway\./);
  assert.match(worth(PLAN, 0), /of trips \(stops, customs-office pickups/);
});
