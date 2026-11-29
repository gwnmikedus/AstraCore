const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const path = require('node:path');
const guide = readFileSync(path.join(__dirname, '../src/astracore/modules/pi/templates/pi/guide.html'), 'utf8') + readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
const code = guide.slice(guide.indexOf('function setHint('), guide.indexOf('async function load(step)'));

function fixture(noArea = false) {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, {innerHTML: '', textContent: '', dataset: {}});
    return nodes.get(id);
  };
  const options = [1, 2, 3].map(id => ({dataset: {id: JSON.stringify(id)}, tabIndex: -1,
    getAttribute() { return this.failed ? 'true' : 'false'; }, focus() { context.focused = id; }}));
  const chosen = [];
  const context = {OPTIONAL_IDS: new Set(['share','chain','batch']), questionPosition: () => 2,
    additionalChoicesHTML: () => '', wireAdditionalChoices() {}, backIndex: () => 0, nextIndex: () => 2,
    $, cur: 1, QUESTIONS: 8, st: {home_system: 'Fictional Home', selected_constellations: noArea ? [] : [1]}, saving: false, results: {}, picks: {},
    SELL_COVERAGE: {local: true, courier: true, trade_hub: false}, saved: {},
    resultBasis: {}, answered: new Set(), STEP_CONTEXT: {cycle: 'Pick a rhythm'}, esc: String,
    FLOW: require('../src/astracore/static/js/guide-flow.js'), HOME_MARKET: 'Fictional Region', complete: {},
    AC: {icon: () => ''}, hourPicker: () => '', blockedNote: () => '', stepHelp: () => '', wireHour() {}, navigate() {}, commit() {}, go() {},
    choose: (step, id) => chosen.push(id), paint() {}, load() {},
    optOf: (step, id) => (step.options || []).find(o => o.id === id),
    document: {querySelectorAll: () => options}};
  vm.createContext(context);
  vm.runInContext(guide.slice(guide.indexOf('const SELL ='), guide.indexOf('const STEPS =')), context);
  vm.runInContext(guide.match(/^const routineOnly = .*$/m)[0] + code, context);
  context.showQuestion({id: 'cycle', q: 'How often?', match: () => 1,
    options: options.map((o, i) => ({id: i + 1, label: 'Answer ' + (i + 1), blurb: 'Details'}))});
  return {context, $, options, chosen};
}

const key = value => ({key: value, preventDefault() {}});

test('answer names reference their labels, with blurb and results separate', () => {
  const {$} = fixture();
  const html = $('q').innerHTML;
  assert.match(html, /aria-labelledby="answer-name-0" aria-describedby="answer-blurb-0 answer-results-0"/);
  assert.match(html, /id="answer-name-0">Answer 1/);
  assert.match(html, /id="answer-results-0"/);
  assert.match(guide, /id="wizard-status"[^>]*role="status"[^>]*aria-live="polite"/);
});

test('loading announcements use one persistent region across question renders', () => {
  const {context, $} = fixture();
  const live = $('wizard-status');
  assert.equal(live.textContent, 'Comparing setups with your characters…');
  context.setHint('AstraCore is busy, your plan is queued…');
  assert.equal(live.textContent, $('navhint').textContent);
  context.showQuestion({id: 'cycle', q: 'Again?', match: () => 1, options: []});
  assert.equal($('wizard-status'), live);
  assert.equal(live.textContent, 'Comparing setups with your characters…');
});

test('arrows and Home/End move focus during loading without selecting an unavailable answer', () => {
  const {context, options, chosen} = fixture();
  options[0].onkeydown(key('ArrowRight'));
  assert.equal(context.focused, 2);
  assert.deepEqual(options.map(o => o.tabIndex), [-1, 0, -1]);
  options[1].onkeydown(key('End'));
  assert.equal(context.focused, 3);
  options[2].onkeydown(key('Home'));
  assert.equal(context.focused, 1);
  assert.deepEqual(chosen, []);
});

test('attempting to select a loading or failed answer explains why it is unavailable', () => {
  const {context, $, options, chosen} = fixture();
  options[0].onkeydown(key('Enter'));
  assert.match($('wizard-status').textContent, /Comparing setups/);
  context.results.cycle = {};
  options[0].failed = true;
  options[0].onclick();
  assert.match($('wizard-status').textContent, /unavailable/);
  context.saving = true;
  options[0].onclick();
  assert.match($('wizard-status').textContent, /Saving your answer/);
  assert.deepEqual(chosen, []);
});

test('ready answers retain arrow selection and saving prevents answer changes', () => {
  const {context, options, chosen} = fixture();
  context.results.cycle = {1: {}, 2: {}, 3: {}};
  options[0].onkeydown(key('ArrowRight'));
  assert.deepEqual(chosen, [2]);
  options[2].onclick();
  assert.deepEqual(chosen, [2, 3]);
  context.saving = true;
  options[2].onkeydown(key('Home'));
  options[0].onclick();
  assert.deepEqual(chosen, [2, 3]);
});

// A fake element inside a card's open "More figures" section: `closest` finds the section and the listed
// controls it sits in (its <summary> toggle, a "?" button, a link).
const inside = (...controls) => ({closest: selector => selector.split(', ').some(s => s === '.answer-details' || controls.includes(s)) ? {} : null});

test('a card\'s own controls (More figures toggle, ? buttons, links) handle mouse and keyboard without selecting it', () => {
  const {context, options, chosen} = fixture();
  context.results.cycle = {1: {}, 2: {}, 3: {}};
  for (const target of [inside('summary'), inside('button'), inside('a')]) {
    options[0].onclick({target});
    for (const value of ['Enter', ' ', 'ArrowRight', 'Home']) options[0].onkeydown({...key(value), target});
  }
  assert.deepEqual(chosen, []);
  assert.equal(context.focused, undefined);
  options[0].onkeydown(key('Enter'));
  assert.deepEqual(chosen, [1]);
});

test('a click on the figures inside an open More figures section picks that card (#380)', () => {
  const {context, options, chosen} = fixture();
  context.results.cycle = {1: {}, 2: {}, 3: {}};
  options[1].onclick({target: inside()});   // e.g. the "Restarts / week" row: no control of its own
  assert.deepEqual(chosen, [2]);
  // Pick 3, open card 2's figures and 1's (no change), then click card 3 again: the last card picked is the answer.
  options[2].onclick({target: inside()});
  options[1].onclick({target: inside('summary')});
  options[0].onclick({target: inside('summary')});
  options[2].onclick({target: inside()});
  assert.deepEqual(chosen, [2, 3, 3]);
});


test('no selling route never blocks an earlier step: comparisons assume an own trip and say so', () => {
  const {context, $} = fixture();
  context.SELL_COVERAGE = {local: false, courier: false, trade_hub: false};
  let loads = 0;
  context.load = () => loads++;
  context.showQuestion({id: 'tier', q: 'Products?', match: () => 1, options: []});
  assert.equal(loads, 1);
  assert.match($('q').innerHTML, /id="own-trip-note"/);
  assert.match($('q').innerHTML, /assume you haul to Jita or Amarr yourself/);
  assert.doesNotMatch($('q').innerHTML, /enable-own-trip|flash warn/);
  assert.equal(context.compareBase().use_self_haul, true);   // compared as an own trip
  assert.equal(context.st.use_self_haul, undefined);         // but nothing is saved or changed
});

test('Goal never mentions or waits on the selling route', () => {
  const {context, $} = fixture();
  context.SELL_COVERAGE = {local: false, courier: false, trade_hub: false};
  context.cur = 0;
  context.clearTimeout = () => {};
  context.setTimeout = () => 0;
  context.prefetchNext = () => {};
  context.showQuestion({id: 'goal', isGoal: true, q: 'What do you want?', match: () => 'balanced', options: []});
  assert.doesNotMatch($('q').innerHTML, /own-trip|courier/i);
  assert.match($('q').innerHTML, /<button id="next" aria-describedby="next-reason" aria-disabled="false">/);
});

test('Selling explains the missing courier where the own trip is chosen', () => {
  const {context, $} = fixture();
  context.SELL_COVERAGE = {local: false, courier: false, trade_hub: false};
  context.showQuestion({id: 'sell', q: 'Selling?', match: () => null, options: [{id: 'self', label: 'Own trip'}]});
  assert.match($('q').innerHTML, /class="flash warn" id="own-trip-note".*No courier serves this drop-off/s);
});

test('outside selling offers own trips and hides unreachable Delve or courier choices', () => {
  const {context, $} = fixture();
  context.SELL_COVERAGE = {local: false, courier: false, trade_hub: false};
  context.st.use_self_haul = true;
  context.showQuestion({id: 'sell', q: 'Selling?', match: () => 'self', options: [
    {id: 'nohaul', label: 'Delve'}, {id: 'courier', label: 'VOC'},
    {id: 'self', label: 'Own trip'}, {id: 'orders', label: 'List orders'}]});
  assert.match($('q').innerHTML, /Own trip/);
  assert.doesNotMatch($('q').innerHTML, /answer-name-\d+">(?:Delve|VOC|List orders)/);
});
test('logins without an area can be selected without unavailable income comparisons', () => {
  const {context, $, options, chosen} = fixture(true);
  assert.doesNotMatch($('q').innerHTML, /id="answer-results-0"/);
  assert.match($('wizard-status').textContent, /Income comparisons follow once you choose an area/);
  options[1].onclick();
  assert.deepEqual(chosen, [2]);
});

test('a saved answer the drop-off no longer offers is not pre-selected, so Continue never waits on it', () => {
  const {context} = fixture();
  context.SELL_COVERAGE = {local: false, courier: false, trade_hub: false};
  context.answered.add('sell');
  context.showQuestion({id: 'sell', q: 'Selling?', match: () => 'nohaul', options: [
    {id: 'nohaul', label: 'Home'}, {id: 'self', label: 'Own trip'}]});
  assert.equal(context.picks.sell, undefined);
});

test('Products starts with market access, and explains why no tier changes a home-market-only plan (#377)', () => {
  const {context, $} = fixture();
  context.SELL_COVERAGE = {local: true, buyback: false, courier: false, trade_hub: false};
  const options = [1, 2, 3, 4].map(id => ({id, label: 'Up to P' + id, patch: {max_tier: id}}));
  const step = {id: 'tier', q: 'Products?', match: () => 1, options};
  context.showQuestion(step);
  assert.match($('q').innerHTML, /<p class="market-access limited" id="market-access"><span>Market access from Fictional Home: home market \(Fictional Region\) only\.<\/span><\/p>/);

  Object.assign(context, {value: (s, r) => r.isk, HOME_SALE_NOTE: 'Regional estimate.',
    byEffort: (s, res) => s.options.filter(o => res[o.id] && !res[o.id].error)});
  context.AC.aboutSame = (a, b) => Math.abs(a - b) < 0.5e6;
  const card = isk => ({isk, mix: 'P1', totals: {capital_isk: 0}, home_sale_unverified: true});
  const res = {1: card(33e6), 2: card(33.2e6), 3: card(33e6), 4: card(33.1e6)};
  assert.equal(context.cannotChangeHTML(step, res), '');          // not all cards are in yet
  context.complete.tier = true;
  const html = context.cannotChangeHTML(step, res);
  assert.match(html, /None of these answers changes your plan\./);
  assert.match(html, /No courier or trade hub is reachable from Fictional Home, so every product is valued at your home market \(Fictional Region\) only: P3 and P4 have few or no buyers there/);
  assert.match(html, /Regional estimate\./);                       // the home-sale caveat isn't lost

  res[2] = {...card(40e6), mix: 'P2'};                              // P2 pays, P3 and P4 add nothing
  res[3] = {...card(40e6), mix: 'P2'}; res[4] = {...card(40.1e6), mix: 'P2'};
  assert.match(context.cannotChangeHTML(step, res), /Higher answers here don’t change your plan\./);

  context.SELL_COVERAGE = {local: true, courier: true, trade_hub: false};   // a courier: the cards really compare
  assert.equal(context.cannotChangeHTML(step, res), '');
  context.showQuestion(step);
  assert.match($('q').innerHTML, /<p class="market-access" id="market-access"><span>Market access from Fictional Home: home market \(Fictional Region\) and courier to Jita \/ Amarr\. Until you choose at Selling, these cards assume the best-paying route: courier to Jita \/ Amarr and list sell orders\. Selling then compares it with simpler routes\.<\/span><\/p>/);
  // #391: Products and Buying are planned with that route until Selling is answered; other steps keep the saved one.
  assert.equal(context.compareBase(step).use_sell_orders, true);
  assert.equal(context.compareBase({id: 'buy'}).use_jita, true);
  assert.equal(context.compareBase({id: 'share'}).use_sell_orders, undefined);
  context.answered.add('sell');
  Object.assign(context.st, {use_jita: true, use_amarr: true});
  context.STEPS = [{id: 'sell', match: () => 'courier', options: [{id: 'courier', label: 'Courier to Jita / Amarr'}]}];
  assert.equal(context.compareBase(step).use_sell_orders, undefined);   // the pilot's own Selling answer
  context.showQuestion(step);
  assert.match($('q').innerHTML, /and courier to Jita \/ Amarr\. These cards use your Selling answer: Courier to Jita \/ Amarr\.<\/span>/);
  context.answered.delete('sell');
  context.showQuestion({...step, id: 'share'});                    // other steps: no summary
  assert.doesNotMatch($('q').innerHTML, /market-access/);
});

test('Travel range wires the hour control before the area starts comparing (#395)', () => {
  const {context} = fixture();
  const order = [];
  context.hourControl = null;
  context.wireHour = () => { order.push('hour'); context.hourControl = {setValue() {}, setDisabled() {}}; };
  context.areaAdvanced = () => '';
  // wireArea starts load() → paint() straight away when a home is set; paint needs the hour control.
  context.wireArea = () => { order.push('area'); assert.ok(context.hourControl, 'hour control wired before wireArea'); };
  context.showQuestion({id: 'area', isArea: true, q: 'How far?', match: () => 1,
    options: [{id: 1, label: 'Near', blurb: 'Fictional'}]});
  assert.deepEqual(order, ['hour', 'area']);
});
