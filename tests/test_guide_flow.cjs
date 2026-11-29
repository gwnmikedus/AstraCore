// The guided wizard's words for its states (js/guide-flow.js) and the CSS that goes with them (#300).
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const flow = require('../src/astracore/static/js/guide-flow.js');

const read = rel => readFileSync(path.join(__dirname, '..', 'src', 'astracore', rel), 'utf8');

test('Continue always has a reason when it cannot go on, and none when it can', () => {
  const {continueReason: why} = flow;
  assert.equal(why({routine: true, pick: 'balanced'}), '');                       // Goal: never blocked by selling
  assert.equal(why({routine: true, pick: null}), 'Pick an answer to continue');
  assert.equal(why({saving: true, pick: 1, pickReady: true}), 'Saving your answer…');
  assert.equal(why({isArea: true, hasArea: false}), 'Choose an area to continue');
  assert.match(why({comparing: true}), /^Comparing setups/);
  assert.equal(why({comparing: false}), 'Pick an answer to continue');
  assert.match(why({pick: 2, pickReady: false}), /Waiting/);
  assert.equal(why({pick: 2, pickError: true}), 'Pick another answer to continue');
  assert.equal(why({pick: 2, pickReady: true}), '');
  for (const reason of [why({saving: true}), why({comparing: true}), why({pick: 1})]) assert.ok(reason.length <= 60, reason);
});

test('a locked tracker step names the first step still open before it', () => {
  const steps = [{id: 'goal', title: 'Goal', answered: true}, {id: 'cycle', title: 'Logins', answered: true},
    {id: 'area', title: 'Area', answered: false}, {id: 'tier', title: 'Products', answered: false},
    {id: 'sell', title: 'Selling', answered: false}, {id: 'plan', title: 'Your plan', result: true}];
  assert.equal(flow.trackLockReason(steps, 3), 'Finish the Area step first');
  assert.equal(flow.trackLockReason(steps, 5), 'Finish the Area step first');
  assert.equal(flow.trackLockReason(steps, 2), '');
  assert.equal(flow.trackLockReason(steps, 3, {saving: true}), 'Saving your answer…');
  const allAnswered = steps.map(s => ({...s, answered: !s.result}));
  assert.equal(flow.trackLockReason(allAnswered, 5, {optionalConfirmed: false}), 'Confirm the Selling step first');
  assert.equal(flow.trackLockReason(allAnswered, 5, {optionalConfirmed: false, current: 4}), 'Confirm and build first');
});

test('plan progress moves through honest stages and stays on the last one', () => {
  const seen = [0, 1000, 3000, 7000, 11000, 30000, 600000].map(flow.planStage);
  assert.equal(seen[0], seen[1]);
  assert.equal(new Set(seen).size, 5);
  assert.match(seen[2], /market depth/);
  assert.equal(seen.at(-1), seen.at(-2));
  for (const text of seen) assert.match(text, /…$/);
});

test('progress scale and step direction', () => {
  assert.equal(flow.progressScale(3, 6), 0.5);
  assert.equal(flow.progressScale(9, 6), 1);
  assert.equal(flow.progressScale(-1, 6), 0);
  assert.equal(flow.progressScale(1, 0), 0);
  assert.equal(flow.stepDirection(1, 2), 'forward');
  assert.equal(flow.stepDirection(4, 0), 'back');
  assert.equal(flow.stepDirection(2, 2), '');
});

test('wizard CSS: progress by transform, motion off under reduced motion, phone hero on one line', () => {
  const css = read('static/css/plan.css');
  assert.match(css, /\.page-guide \.track::after \{[^}]*transform: scaleX\(var\(--progress-scale, 0\)\)/);
  assert.doesNotMatch(css.match(/\.page-guide \.track::after \{[^}]*\}/)[0], /transition: width/);
  const reduced = css.slice(css.indexOf('@media (prefers-reduced-motion: reduce)'));
  assert.match(reduced, /\.track::after \{ transition: none; \}/);
  assert.match(reduced, /\.plan-progress::before \{ animation: none; \}/);
  const phone = css.slice(css.indexOf('@media (max-width: 760px)'), css.indexOf('@media (prefers-reduced-motion'));
  assert.match(phone, /\.page-guide \.g-head-line \{ display: block;/);
  assert.match(phone, /\.characters-panel/);
  const guide = read('static/js/guide.js');
  assert.match(guide, /function slideIn\(el, direction\) \{\n  if \([^)]*prefers-reduced-motion: reduce\)'\)\.matches\) return;/);
  assert.doesNotMatch(guide, /AC\.enterPanel\(\$\('q'\)\)/);
  const html = read('modules/pi/templates/pi/guide.html');
  assert.match(html, /asset\('css\/plan\.css'\)/);
  assert.ok(html.indexOf("asset('js/guide-flow.js')") < html.indexOf("asset('js/guide.js')"));
});

test('the wizard never sets the disabled property on Continue or the tracker', () => {
  const guide = read('static/js/guide.js');
  assert.doesNotMatch(guide, /\$\('next'\)\.disabled|\$\('back'\)\.disabled/);
  assert.doesNotMatch(guide, /\$\{disabled \? 'disabled' : ''\}/);
  assert.match(guide, /aria-describedby="next-reason"/);
  assert.match(guide, /\$\{locked \? 'aria-disabled="true"' : ''\}/);
});

test('where to run PI: recommend by ISK minus time, and only move for a clear gain (#393)', () => {
  const {whereToRun} = flow;
  const opts = [{id: 'stay', system: 'Fictional Home', moves: false}, {id: 'best_area', system: 'Fictional Rich', moves: true},
    {id: 'courier', system: 'Fictional Pickup', moves: true}, {id: 'wider', system: 'Fictional Home', moves: false}];
  const c = (isk, minutes, stage = 0) => ({totals: {isk_per_day: isk}, facts: {minutes_per_week: minutes, stage_jumps: stage}});
  assert.equal(whereToRun(opts, {}), null);                                        // nothing to compare with yet
  assert.equal(whereToRun(opts, {stay: {error: 'x'}}), null);
  // The pickup earns more and saves the staging trip.
  let rec = whereToRun(opts, {stay: c(10e6, 120, 8), courier: c(14e6, 80), best_area: c(11e6, 120)});
  assert.equal(rec.id, 'courier'); assert.equal(rec.why, 'courier_stage'); assert.equal(rec.stage_jumps, 8);
  assert.deepEqual(rec.delta, {isk: 4e6, minutes: -40});
  // A move worth less than MOVE_MARGIN of staying's ISK: stay, naming the closest option.
  rec = whereToRun(opts, {stay: c(10e6, 120), best_area: c(10.5e6, 120)});
  assert.equal(rec.id, 'stay'); assert.equal(rec.why, 'small_gain'); assert.equal(rec.other, 'best_area');
  // A wider range needs no margin: it doesn't move.
  rec = whereToRun(opts, {stay: c(10e6, 120), wider: c(10.5e6, 120)});
  assert.equal(rec.id, 'wider');
  // Time counts: more ISK for far more time loses at a high hour value.
  rec = whereToRun(opts, {stay: c(10e6, 60), best_area: c(12e6, 600)}, {hourIsk: 50e6});
  assert.equal(rec.id, 'stay'); assert.equal(rec.why, 'best');
  rec = whereToRun(opts, {stay: c(10e6, 60), best_area: c(12e6, 60)});
  assert.equal(rec.id, 'best_area'); assert.equal(rec.why, 'best_area');
});
