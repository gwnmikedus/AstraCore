// Products and Buying are scored before Selling: the wizard says which markets value their cards, and
// why higher tiers or bigger budgets can't change the plan when only the home market is reachable (#377).
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const flow = require('../src/astracore/static/js/guide-flow.js');

const read = rel => readFileSync(path.join(__dirname, '..', 'src', 'astracore', rel), 'utf8');
const same = (a, b) => Math.abs(a - b) < Math.max(0.5e6, 0.01 * Math.max(Math.abs(a), Math.abs(b)));
const HOME = {local: true, buyback: false, courier: false, trade_hub: false};

test('home market only: limited, with the reason in plain words', () => {
  const access = flow.marketAccess(HOME, {home: 'Home-1', homeMarket: 'Region A'});
  assert.equal(access.limited, true);
  assert.equal(access.summary, 'Market access from Home-1: home market (Region A) only.');
  assert.match(access.why, /^No courier or trade hub is reachable from Home-1/);
  assert.match(access.why, /your home market \(Region A\) only/);
  assert.match(access.why, /P3 and P4 have few or no buyers there/);
  assert.match(access.why, /inputs can only be bought from what’s for sale there/);
  assert.match(access.why, /Selling step/);
});

test('a buyback still values P3/P4: the reason does not claim they have no buyers', () => {
  const access = flow.marketAccess({...HOME, buyback: true}, {home: 'Home-1', homeMarket: 'Region A'});
  assert.equal(access.limited, true);
  assert.equal(access.summary, 'Market access from Home-1: home market (Region A) and corp buyback only.');
  assert.doesNotMatch(access.why, /P3 and P4/);
  assert.match(access.why, /corp buyback/);
});

test('a courier, a trade hub or the pilot’s own trip reaches Jita or Amarr: not limited', () => {
  const courier = flow.marketAccess({...HOME, courier: true}, {home: 'Home-1', homeMarket: 'Region A'});
  assert.deepEqual(courier, {limited: false, why: '',
    summary: 'Market access from Home-1: home market (Region A) and courier to Jita / Amarr.'});
  const hub = flow.marketAccess({local: true, courier: true, trade_hub: true}, {home: 'Jita'});
  assert.equal(hub.limited, false);
  assert.equal(hub.summary, 'Market access from Jita: home market and trade hub.');
  const own = flow.marketAccess(HOME, {home: 'Home-1', selfHaul: true});
  assert.equal(own.limited, false);
  assert.match(own.summary, /your own trip to Jita \/ Amarr\.$/);
});

test('nothing known (no coverage yet): no summary and no explanation', () => {
  assert.deepEqual(flow.marketAccess(undefined), {limited: false, summary: '', why: ''});
  assert.deepEqual(flow.marketAccess({}), {limited: false, summary: '', why: ''});
});

test('alike answers: all the same plan, a higher answer that repeats the one before, or real choices', () => {
  const plan = (value, mix = 'P1', capital = 0) => ({value, mix, capital});
  // Four tiers, one plan (32.8M–33.9M/day, the issue's example: within 1% counts as the same only if close).
  assert.equal(flow.alikeAnswers([plan(33.0e6), plan(33.1e6), plan(33.0e6), plan(33.2e6)], same), 'all');
  // P3 and P4 change nothing over P2.
  assert.equal(flow.alikeAnswers([plan(20e6), plan(30e6, 'P2'), plan(30e6, 'P2'), plan(30.1e6, 'P2')], same), 'some');
  // Every answer is a real choice.
  assert.equal(flow.alikeAnswers([plan(20e6), plan(30e6, 'P2'), plan(40e6, 'P3')], same), '');
  // Buying: same ISK but ISK tied up differs, so it's a different plan.
  assert.equal(flow.alikeAnswers([plan(30e6), plan(30e6, 'P1', 1e9)], same), '');
  // A card without a plan (still loading or failed): no claim either way.
  assert.equal(flow.alikeAnswers([plan(30e6), null, plan(30e6)], same), '');
  assert.equal(flow.alikeAnswers([plan(30e6)], same), '');
});

test('the wizard shows market access at the start of Products and Buying and explains alike answers first', () => {
  const js = read('static/js/guide.js');
  assert.match(js, /const MARKET_STEPS = new Set\(\['tier', 'buy'\]\)/);
  assert.match(js, /\$\{ownTripNoteHTML\(step\)\}\s*\$\{marketAccessHTML\(step\)\}/);
  assert.match(js, /function marketAccess\(\) \{\s*return FLOW\.marketAccess\(SELL_COVERAGE,/);
  // Checked before the home-sale note returns early, so the reason is never hidden by it.
  assert.match(js, /function advice\(step, rec, pick\) \{\s*const res = results\[step\.id\]; if \(!res\) return '';\s*const limit = cannotChangeHTML\(step, res\);\s*if \(limit\) return limit;/);
  // Coverage that arrives with the cards updates the summary in place.
  assert.match(js, /\$\('market-access'\)\.outerHTML = marketAccessHTML\(step\)/);
  assert.match(read('static/css/plan.css'), /\.page-guide \.market-access\.limited \{ color: var\(--status-warn\); \}/);
});
