// #431: an "own production only" Selling card also sets Buying to own production. When the pilot already went
// through Buying on this page (picked "Buy, up to 1B") and comes back to Selling, the Buying step must open on
// own production and Confirm must keep it, not put the earlier 1B pick back. Fictional data only.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const path = require('node:path');
const guide = readFileSync(path.join(__dirname, '../src/astracore/modules/pi/templates/pi/guide.html'), 'utf8') + readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');

const IDS = ['goal', 'cycle', 'home', 'sell', 'area', 'tier', 'buy'];

function fixture(settings = {}) {
  const calls = [];
  const context = {FLOW: require('../src/astracore/static/js/guide-flow.js'), S: {home_system: 'Fictional Home', guide_step: 6,
    answered: IDS, effort: 50, cycle_days: 3, max_systems: 3, max_jumps: 3, max_tier: 4, hour_isk: -1, ship_every_days: 14,
    buy_inputs: true, input_budget_isk: 1e9, ...settings}, SELLER: {}, HOME_MARKET: 'Home', API: '/pi/api', PLANNABLE: 1,
    Promise, window: {}, document: {querySelectorAll: () => []}, $: () => ({style: {}}), stepHelp: () => '', setHint() {}};
  context.window = context;
  vm.createContext(context);
  for (const file of ['fmt.js', 'plan-compare.js'])
    vm.runInContext(readFileSync(path.join(__dirname, '../src/astracore/static/js', file), 'utf8'), context);
  context.AC.post = async (url, body) => { calls.push(JSON.parse(JSON.stringify(body))); return {ok: true}; };
  context.esc = context.AC.esc;
  vm.runInContext('var SELL_COVERAGE = {courier: true, local: true};', context);
  vm.runInContext(guide.slice(guide.indexOf('const SELL ='), guide.indexOf('// ---- state')), context);
  vm.runInContext(guide.slice(guide.indexOf('const st ='), guide.indexOf('const STEP_CONTEXT')), context);
  vm.runInContext(guide.match(/^const optOf = .*$/m)[0] + guide.match(/^const answerOf = .*$/m)[0] +
    guide.match(/^const labelOf = .*$/m)[0], context);
  vm.runInContext(guide.slice(guide.indexOf('function stepOptions(step)'), guide.indexOf('// While the pilot reads this question')), context);
  vm.runInContext(guide.slice(guide.indexOf('async function save('), guide.indexOf('// ---- the result')), context);
  const run = code => vm.runInContext(code, context);
  // A question opens as showQuestion() does: its cards, then the saved answer pre-selected unless picked on this
  // page already; when its cards are in, the pick's patch is applied (load()).
  run(`function open(step) {
    step.options = stepOptions(step);
    const m = step.match(st);
    if (picks[step.id] === undefined && answered.has(step.id) && m != null && optOf(step, m)) picks[step.id] = m;
    const answer = answerOf(step, picks[step.id]);
    if (answer) Object.assign(st, answer.patch);
    return picks[step.id];
  }
  function pick(step, id) { picks[step.id] = id; Object.assign(st, answerOf(step, id).patch); }`);
  return {calls, run};
}

const LABELS = {self: ['Haul myself, own production only', 'Haul to Jita / Amarr myself'],
  courier: ['Courier to Jita / Amarr, own production only', 'Courier to Jita / Amarr']};
for (const [route, card] of [['self', 'self_own'], ['courier', 'courier_own']]) {
  test(`"${card}" at Selling sets Buying to own production, after an earlier pass through Buying with 1B`, async () => {
    const {calls, run} = fixture();
    const sell = 'STEPS[3]', buy = 'STEPS[6]';
    // The first pass: Buying opened on the saved 1B answer and was confirmed.
    assert.equal(run(`open(${buy})`), 'b1');
    await run(`save(${buy}, 7)`);
    // Back to Selling with the tracker: both own-trip and courier "own production only" cards are offered.
    run(`open(${sell})`);
    assert.ok(run(`${sell}.options.some(o => o.id === '${card}')`));
    run(`pick(${sell}, '${card}')`);
    await run(`save(${sell}, 4)`);
    assert.equal(calls.at(-1).buy_inputs, false);
    assert.equal(calls.at(-1).input_budget_isk, 0);
    assert.equal(run(`labelOf(${sell})`), LABELS[route][0]);   // the tracker while the next steps are open
    // Travel range and Products unchanged, then Buying: it opens on own production and Confirm keeps it.
    assert.equal(run(`open(${buy})`), 'own');
    await run(`save(${buy}, 7)`);
    assert.equal(calls.at(-1).buy_inputs, false);
    assert.equal(calls.at(-1).input_budget_isk, 0);
    assert.equal(run('saved.buy_inputs'), false);
    // Selling now names the plain answer (one own-trip / courier card again), and reopens on it.
    assert.equal(run(`${sell}.match(st)`), route);
    assert.equal(run(`labelOf(${sell})`), LABELS[route][1]);
    assert.equal(run(`labelOf(${buy})`), 'Only my own production');
    assert.equal(run(`open(${sell})`), route);
  });
}

test('"with bought inputs" at Selling keeps the earlier Buying pick', async () => {
  const {calls, run} = fixture();
  assert.equal(run('open(STEPS[6])'), 'b1');
  run('open(STEPS[3])');
  run("pick(STEPS[3], 'self')");
  await run('save(STEPS[3], 4)');
  assert.equal(calls.at(-1).buy_inputs, true);
  assert.equal(run('open(STEPS[6])'), 'b1');
  await run('save(STEPS[6], 7)');
  assert.equal(calls.at(-1).input_budget_isk, 1e9);
});

test('Buying at own production drops a Selling "own production only" pick that no longer exists', async () => {
  const {run} = fixture({use_self_haul: true, use_jita: true, use_amarr: true});
  run('open(STEPS[3])');
  run("pick(STEPS[3], 'self_own')");
  await run('save(STEPS[3], 4)');
  assert.equal(run('open(STEPS[6])'), 'own');
  await run('save(STEPS[6], 7)');
  assert.equal(run('open(STEPS[3])'), 'self');
});
