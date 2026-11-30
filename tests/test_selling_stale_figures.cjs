// #408: a question's cards only ever show figures for the answers on screen. After a change (another Travel
// range, say) the previous setup's cards are dropped, a late card planned for other answers is ignored, and a
// failed comparison keeps the pilot's pick, open details and the Retry button through every repaint.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');
const FLOW = require('../src/astracore/static/js/guide-flow.js');

const guide = readFileSync(path.join(__dirname, '../src/astracore/modules/pi/templates/pi/guide.html'), 'utf8') +
  readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
const SELL_OPTIONS = [
  {id: 'courier', label: 'Courier', patch: {use_self_haul: false, use_jita: true}},
  {id: 'self', label: 'Haul myself', patch: {use_self_haul: true, use_jita: true}},
];

test('the answers key follows the other answers, not this question’s own fields or key order', () => {
  const a = FLOW.answersKey({max_systems: 6, max_jumps: 6, use_self_haul: false, hour_isk: 0}, SELL_OPTIONS);
  assert.match(a, /^[a-z0-9]+$/);
  assert.equal(FLOW.answersKey({hour_isk: 0, use_self_haul: true, max_jumps: 6, max_systems: 6}, SELL_OPTIONS), a);
  assert.notEqual(FLOW.answersKey({max_systems: 1, max_jumps: 0, use_self_haul: false, hour_isk: 0}, SELL_OPTIONS), a);
  assert.notEqual(FLOW.answersKey({max_systems: 6, max_jumps: 6, hour_isk: 50e6}, SELL_OPTIONS), a);
  assert.equal(FLOW.answersKey({c: [1, {b: 2, a: 1}]}), FLOW.answersKey({c: [1, {a: 1, b: 2}]}));
  assert.ok(FLOW.cardMatches({id: 1, basis: a}, a));
  assert.ok(!FLOW.cardMatches({id: 1, basis: 'other'}, a));
  assert.ok(FLOW.cardMatches({id: 1}, a));          // an older server without keys
});

// ---- load(): the real code from showQuestion's helpers to the comparison table, with a scripted stream ----
function wizard() {
  const painted = [], posts = [];
  let stream;
  const step = {id: 'sell', title: 'Selling', options: SELL_OPTIONS, match: () => null};
  const context = {
    STEPS: [step], cur: 0, seq: 0, comparisonRequest: null, saving: false, FLOW,
    st: {home_system: 'Fictional Home', selected_constellations: [1], max_systems: 0, max_jumps: 6, use_self_haul: false},
    results: {}, complete: {}, resultBasis: {}, comparisonFailed: {}, picks: {}, saved: {}, SELL_COVERAGE: {},
    API: '/pi/api', AbortController, JSON, Object,
    setTimeout: () => 0, clearTimeout() {},
    $: () => ({innerHTML: '', textContent: ''}),
    needsOwnTrip: () => false, setHint() {}, compareBase: () => ({...context.st}), recommend: () => 'courier',
    paint: s => painted.push(Object.entries(context.results[s.id] || {}).map(([id, c]) => `${id}:${c.totals.isk_per_day}`).join(',')),
    choose(s, id) { context.picks[s.id] = id; }, answerOf: (s, id) => s.options.find(o => o.id === id),
    nextIndex: i => i + 1, prefetchNext() {},
    AC: {post: async () => ({}), postStream: (url, body, opts) => new Promise(resolve => {
      posts.push(body);
      stream = {emit: e => opts.onEvent(e), end: r => resolve(r)};
    })},
  };
  vm.createContext(context);
  vm.runInContext(guide.match(/^const routineOnly = .*$/m)[0] +
    guide.slice(guide.indexOf('function basisOf('), guide.indexOf('function showQuestion(step)')) +
    guide.slice(guide.indexOf('async function load(step)'), guide.indexOf('// The same answers as a table')), context);
  return {context, step, painted, posts, stream: () => stream};
}
const card = (id, isk, basis) => ({card: {id, basis, totals: {isk_per_day: isk}}});

test('after a Travel range change, delayed cards never sit next to the previous setup’s figures', async () => {
  const {context, step, painted, posts, stream} = wizard();
  let loading = context.load(step);
  const wide = posts[0].basis;
  stream().emit(card('courier', 586.3e6, wide));
  stream().emit(card('self', 600e6, wide));
  stream().end({done: true});
  await loading;
  assert.equal(painted.at(-1), 'courier:586300000,self:600000000');
  context.picks.sell = 'courier';                  // the pilot's confirmed pick

  Object.assign(context.st, {max_systems: 1, max_jumps: 0});   // Travel range → One system, then back to Selling
  loading = context.load(step);
  const compact = posts[1].basis;
  assert.notEqual(compact, wide);
  assert.equal(painted.at(-1), '');                // the six-jump cards are gone before anything new arrives
  stream().emit(card('self', 999e6, wide));        // a late card planned for the old answers: ignored
  assert.equal(painted.at(-1), '');
  stream().emit(card('courier', 128.4e6, compact));
  assert.equal(painted.at(-1), 'courier:128400000');   // only current figures, the other card still waiting
  stream().emit(card('self', 146.4e6, compact));
  stream().end({done: true});
  await loading;
  assert.equal(painted.at(-1), 'courier:128400000,self:146400000');
  assert.equal(context.picks.sell, 'courier');
  assert.equal(context.complete.sell, true);
});

test('a retry with the same answers keeps the figures it already has while it plans again', async () => {
  const {context, step, painted, posts, stream} = wizard();
  let loading = context.load(step);
  stream().emit(card('courier', 128.4e6, posts[0].basis));
  stream().end({error: 'Fixture comparison outage'});
  await loading;
  assert.equal(context.comparisonFailed.sell, true);
  assert.equal(context.complete.sell, false);
  loading = context.load(step);                    // Retry
  assert.equal(context.comparisonFailed.sell, false);
  assert.equal(painted.at(-1), 'courier:128400000');
  stream().emit(card('courier', 128.4e6, posts[1].basis));
  stream().emit(card('self', 146.4e6, posts[1].basis));
  stream().end({done: true});
  await loading;
  assert.equal(context.complete.sell, true);
});

// ---- paint(): the real card painter with a small fake DOM ----
function page() {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, {id, innerHTML: '', setAttribute() {}, addEventListener() {}});
    return nodes.get(id);
  };
  // Each card's .res is one HTML string; the details toggle never matches, so every paint rebuilds the card and
  // the open state comes only from what the page remembers (answerDetailsOpen), as after a real rebuild.
  const cards = SELL_OPTIONS.map(o => {
    const res = {innerHTML: '<div class="skel"></div>'};
    const details = {dataset: {key: ''}, open: false, addEventListener(type, f) { this[type] = f; }, querySelector: () => ({})};
    const badges = {innerHTML: ''};
    return {dataset: {id: JSON.stringify(o.id)}, res, details, badges, classList: {toggle() {}, add() {}}, setAttribute() {},
      querySelector: sel => ({'.res': res, '.answer-details': details, '.badges': badges, '.bar i': {style: {}},
        '.answer-figures': {}, '.answer-more': {}, '.answer-notes': {}})[sel] || null};
  });
  const result = isk => ({totals: {isk_per_day: isk, m3_per_week: 1, restarts_per_week: 1, systems: 1, factories: 0},
    mix: 'Fictional mix', channels: [], sell_net_per_cycle: 1});
  const context = {$, answerDetailsOpen: new Set(), results: {sell: {}}, complete: {sell: false}, picks: {sell: 'courier'},
    saving: false, st: {}, routineOnly: () => false, recommend: () => 'courier', emptyPlan: () => false, setNext() {}, nextReason: () => '',
    value: (s, r) => r && !r.error ? r.totals.isk_per_day : null, optOf: (s, id) => SELL_OPTIONS.find(o => o.id === id), loginMinutes: () => null, tripMinutes: () => 60,
    isk: v => `${v / 1e6}M`, duration: String, count: String, m3: String, num: String,
    esc: v => String(v).replace(/"/g, '&quot;'), HELP: {}, GLOSSARY: '/g', load: step => { context.loaded = step.id; },
    AC: {hourlyIsk: (week, min) => min > 0 && Number.isFinite(min) ? week / (min / 60) : null, icon: () => '', helpPartsFor: () => ({button: '', answer: ''})}, advice: () => '', compareHTML: () => '',
    hourControl: null, iskPerHour: () => 0, HOUR_DEFAULT: {}, goalId: () => 'max', document: {querySelectorAll: () => cards}};
  vm.createContext(context);
  vm.runInContext(guide.slice(guide.indexOf('function paint(step)'), guide.indexOf('// Products step:')) +
    ';globalThis.comparisonFailedState = comparisonFailed;', context);
  return {context, failed: context.comparisonFailedState, cards, $, result, step: {id: 'sell', metric: 'sell', options: SELL_OPTIONS}};
}

test('a card without figures for the current answers shows placeholders, not the previous setup', () => {
  const {context, cards, result, step} = page();
  context.results.sell = {courier: result(586.3e6), self: result(600e6)};
  context.paint(step);
  assert.match(cards[1].res.innerHTML, /4200M/);   // 600M ISK/day, shown per week
  context.results.sell = {courier: result(128.4e6)};    // the new setup's first card is in
  context.paint(step);
  assert.match(cards[0].res.innerHTML, /898\.8M/);
  assert.doesNotMatch(cards[1].res.innerHTML, /4200M|4104\.1M/);
  assert.match(cards[1].res.innerHTML, /class="skel"/);
});

test('a failed comparison keeps Retry, the pick and open details through repaints', () => {
  const {context, cards, $, result, step, failed} = page();
  context.results.sell = {courier: result(128.4e6)};
  context.paint(step);
  cards[0].details.open = true;
  cards[0].details.toggle();                           // the pilot opened More figures on the picked card
  failed.sell = true;
  context.paint(step);
  assert.match($('advice').innerHTML, /Retry comparison/);
  assert.match(cards[1].res.innerHTML, /No estimate for your current answers yet/);
  context.paint(step);                                 // a click or a streamed card repaints: Retry stays
  assert.match($('advice').innerHTML, /Retry comparison/);
  assert.match(cards[0].querySelector('.badges').innerHTML, /Your pick/);   // no suggestion while incomplete
  $('retry-comparison').onclick();
  assert.equal(context.loaded, 'sell');
  assert.equal(context.picks.sell, 'courier');
  assert.ok(context.answerDetailsOpen.has(JSON.stringify(['sell', 'courier'])));
  assert.match(cards[0].res.innerHTML, /class="answer-details"[^>]* open/);   // still open after the repaints
  failed.sell = false;                                 // the retry succeeded
  context.results.sell.self = result(146.4e6);
  context.paint(step);
  assert.doesNotMatch($('advice').innerHTML, /Retry comparison/);
  assert.match(cards[1].res.innerHTML, /1024\.8M/);
});
