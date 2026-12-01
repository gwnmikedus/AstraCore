// Products and Buying come before Selling, so their cards are valued with the best-paying route the drop-off
// reaches until Selling is answered, and say so (#391).
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const flow = require('../src/astracore/static/js/guide-flow.js');

const read = rel => readFileSync(path.join(__dirname, '..', 'src', 'astracore', rel), 'utf8');
const HOME = {local: true, buyback: false, courier: false, trade_hub: false};

test('a reachable courier: cards assume courier to Jita / Amarr with sell orders until Selling is answered', () => {
  const best = flow.cardSelling({...HOME, courier: true, stage: {pickup: 'Pickup-1', jumps: 8}});
  assert.equal(best.route, 'best');
  assert.match(best.text, /^Until you choose at Selling, these cards assume the best-paying route: courier to Jita \/ Amarr and list sell orders\./);
  assert.match(best.text, /Selling then compares it with simpler routes\.$/);
});

test('a drop-off at a trade hub: the cards sell there', () => {
  const hub = flow.cardSelling({local: true, courier: false, trade_hub: true});
  assert.equal(hub.route, 'best');
  assert.match(hub.text, /sell at the trade hub and list sell orders/);
});

test('Selling answered: the cards use that answer and name it', () => {
  assert.deepEqual(flow.cardSelling({...HOME, courier: true}, {sellAnswered: true, sellLabel: 'Courier to Jita / Amarr'}),
    {route: 'answer', text: 'These cards use your Selling answer: Courier to Jita / Amarr.'});
  assert.equal(flow.cardSelling(HOME, {sellAnswered: true}).text, '');
});

test('no courier: the own-trip note or the home-market explanation says it, nothing extra', () => {
  assert.deepEqual(flow.cardSelling(HOME, {ownTrip: true}), {route: 'own', text: ''});
  assert.deepEqual(flow.cardSelling(HOME), {route: '', text: ''});
  assert.deepEqual(flow.cardSelling(undefined), {route: '', text: ''});
});

test('the wizard plans Products and Buying with the best route and shows it in the market-access line', () => {
  const js = read('static/js/guide.js');
  assert.match(js, /if \(step && MARKET_STEPS\.has\(step\.id\) && cardSelling\(\)\.route === 'best'\) return \{\.\.\.base, \.\.\.SELL\.orders\};/);
  // Own trip first (no courier), and nothing assumed once Selling is answered.
  assert.match(js, /if \(!answered\.has\('sell'\)\) \{\s*if \(needsOwnTrip\(\)\) return \{\.\.\.base, \.\.\.SELL\.self\};/);
  // Cards and the prefetch for the next question use the same base.
  assert.match(js, /const base = compareBase\(step\);/);
  assert.match(js, /base: compareBase\(next\), prefetch: true/);
  // Coverage that arrives with the cards and changes the assumption plans them again.
  assert.match(js, /!!compareBase\(step\)\.use_sell_orders !== !!base\.use_sell_orders\) \{ showQuestion\(step\); return; \}/);
  assert.match(js, /const assumed = cardSelling\(\)\.text \+ buying;/);
  // Products before Buying: not an unlimited budget nobody chose (#530); the line says what the cards assume.
  assert.match(js, /const base = \{\.\.\.st, \.\.\.\(step && step\.id !== 'buy' \? buyBeforeAnswer\(\) : \{\}\)\};/);
  // every step before Buying says so too (#540)
  assert.match(js, /Until you answer Buying, they may buy inputs with up to/);
  assert.match(js, /const BUY_ASSUMED = \{buy_inputs: true, input_budget_isk: 5e9\};/);
  assert.match(js, /Until you choose at Buying, these cards may buy inputs with up to/);
});
