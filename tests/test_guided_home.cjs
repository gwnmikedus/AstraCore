const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const flow = require('../src/astracore/static/js/guide-flow.js');
const source = fs.readFileSync('src/astracore/static/js/guide.js', 'utf8');
const steps = ['goal', 'cycle', 'home', 'sell', 'area', 'tier', 'buy']
  .map(id => ({id, options: []})).concat({id: 'plan'});

test('older fully answered setups return to Home without discarding their other answers', () => {
  const settings = {guide_step: 6, answered: ['goal', 'cycle', 'area', 'tier', 'buy', 'sell']};
  assert.equal(flow.resumeStep(steps, settings), 2);
  assert.deepEqual(settings.answered, ['goal', 'cycle', 'area', 'tier', 'buy', 'sell']);
  assert.equal(flow.resumeStep(steps, {...settings, home_system: 'Fictional Home'}), 2);
  assert.equal(flow.resumeStep(steps, {...settings, home_system: 'Fictional Home',
    answered: [...settings.answered, 'home'], guide_step: 6}), 6);
});

test('a setup with open questions resumes at the first one, whatever position was saved (#425)', () => {
  // Saved with the old order: index 8 was Selling, and Travel range and Products are still open.
  const settings = {home_system: 'Fictional Home', guide_step: 8, answered: ['goal', 'cycle', 'home', 'sell', 'share', 'batch']};
  assert.equal(flow.resumeStep(steps, settings), 4);   // Travel range, the first open question
  assert.equal(flow.resumeStep(steps, {...settings, answered: [...settings.answered, 'area', 'tier', 'buy'], guide_step: 99}), 7);
});

test('selling route choices cannot silently enable local sales or a buyback', () => {
  const ctx = {};
  vm.createContext(ctx);
  vm.runInContext(source.slice(source.indexOf('const SELL ='), source.indexOf('// settings.auto_teamwork')),
    ctx);
  const sell = vm.runInContext('JSON.parse(JSON.stringify(SELL))', ctx);
  for (const id of ['courier', 'self', 'orders']) {
    assert.equal(sell[id].use_local, false);
    assert.equal(sell[id].use_buyback, false);
    assert.equal(sell[id].use_jita, true);
  }
  assert.equal(sell.nohaul.use_buyback, false);
  assert.equal(sell.nohaul.use_local, true);
  assert.equal(sell.buyback.use_local, false);
  assert.equal(sell.buyback.use_jita, false);
  assert.equal(sell.buyback.use_amarr, false);
});

function fixture() {
  const nodes = {}, posts = [], visits = [];
  const get = id => nodes[id] ||= {value: '', dataset: {}, setAttribute() {}};
  const ctx = {st: {home_system: '', max_jumps: 8}, saved: {}, answered: new Set(['goal', 'cycle', 'area', 'sell']),
    results: {area: {old: true}}, complete: {area: true}, picks: {area: 'old'}, SELL_COVERAGE: {},
    saving: false, seq: 1, API: '/pi/api', $: get, esc: String, URLSearchParams,
    backIndex: () => 1, nextIndex: () => 3, saveStatus() {},
    go(index) { visits.push(index); },
    fetch: async () => ({ok: true, json: async () => ({home_system: 'Fictional Home',
      selected_constellations: [1], selling_coverage: {local: true}})}),
    AC: {post: async (url, body) => { posts.push(body); return {ok: true}; }}};
  vm.createContext(ctx);
  vm.runInContext(source.slice(source.indexOf('async function saveHome('), source.indexOf('function showQuestion(')), ctx);
  ctx.showHome({id: 'home'});
  get('home-system').value = 'Fictional Home';
  return {ctx, get, posts, visits};
}

test('confirming a new home saves an anchored answer and requires range and route confirmation', async () => {
  const {ctx, get, posts, visits} = fixture();
  await get('home-form').onsubmit({preventDefault() {}});
  assert.equal(posts.length, 1);
  assert.equal(posts[0].home_system, 'Fictional Home');
  assert.equal(posts[0].hub_system, 'Fictional Home');
  assert.equal(posts[0].auto_area, false);
  assert.equal(posts[0].max_jumps, 6);
  assert.deepEqual(Array.from(ctx.answered), ['goal', 'cycle', 'home']);
  assert.deepEqual(Object.keys(ctx.results), []);
  assert.deepEqual(visits, [3]);
});

test('failed home resolution leaves saved answers intact and allows retry', async () => {
  const {ctx, get, posts, visits} = fixture();
  ctx.fetch = async () => ({ok: false, json: async () => ({error: 'Home system not found.'})});
  await get('home-form').onsubmit({preventDefault() {}});
  assert.equal(posts.length, 0);
  assert.equal(get('home-error').textContent, 'Home system not found.');
  assert.equal(get('home-next').disabled, false);
  assert.deepEqual(Array.from(ctx.answered), ['goal', 'cycle', 'area', 'sell']);
  assert.deepEqual(visits, []);
});
