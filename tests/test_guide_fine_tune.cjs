// #425: the wizard asks in the pilot's order, and the settings that used to be "More options" stops (Planets,
// Teamwork, Batches) are fine-tune settings on the step they belong to. Fictional data only.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const path = require('node:path');
const guide = readFileSync(path.join(__dirname, '../src/astracore/modules/pi/templates/pi/guide.html'), 'utf8') + readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');

function fixture(settings = {}) {
  const calls = [], visits = [], nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, {style: {setProperty(key, value) { this[key] = value; }}});
    return nodes.get(id);
  };
  const context = {FLOW: require('../src/astracore/static/js/guide-flow.js'), S: {home_system: 'Fictional Home', guide_step: 0, answered: [], effort: 50, per_planet: 2, cross_character: true,
    ship_every_days: 21, hour_isk: -1, ...settings}, SELLER: {}, HOME_MARKET: 'Home', API: '/pi/api', PLANNABLE: 1,
    SETTINGS_URL: '/pi/plan/assumptions',
    Promise, window: {}, document: {querySelectorAll: () => []}, $, stepHelp: () => '',
    go(index) { visits.push(index); }, setHint() {},
    commit: async (step, target) => { await context.save(step, target); return true; },
  };
  context.window = context;
  vm.createContext(context);
  for (const file of ['fmt.js', 'plan-compare.js'])
    vm.runInContext(readFileSync(path.join(__dirname, '../src/astracore/static/js', file), 'utf8'), context);
  context.AC.post = async (url, body) => { calls.push({url, body: JSON.parse(JSON.stringify(body))}); return context.reply || {ok: true}; };
  context.esc = context.AC.esc;
  context.AC.icon = () => '';
  vm.runInContext(guide.slice(guide.indexOf('const SELL ='), guide.indexOf('// ---- state')), context);
  vm.runInContext(guide.slice(guide.indexOf('const st ='), guide.indexOf('const STEP_CONTEXT')), context);
  vm.runInContext(guide.match(/^const optOf = .*$/m)[0] + guide.match(/^const answerOf = .*$/m)[0] +
    guide.match(/^const labelOf = .*$/m)[0], context);
  vm.runInContext(guide.slice(guide.indexOf('// ---- question route'), guide.indexOf('// ---- tracker')), context);
  vm.runInContext(guide.slice(guide.indexOf('function drawTrack()'), guide.indexOf('// Leave the current question')), context);
  vm.runInContext(guide.slice(guide.indexOf('async function navigate('), guide.indexOf('// ---- a question')), context);
  vm.runInContext(guide.slice(guide.indexOf('function sellBuyPatch()'), guide.indexOf('function splitSelfHaul(')), context);
  vm.runInContext(guide.slice(guide.indexOf('async function save('), guide.indexOf('// ---- the result')), context);
  const run = code => vm.runInContext(code, context);
  const state = () => JSON.parse(run('JSON.stringify({st, saved, answered:[...answered], cur, picks})'));
  return {context, calls, visits, run, state, $};
}

const IDS = ['goal', 'cycle', 'home', 'sell', 'area', 'tier', 'buy'];

test('seven questions in the order a pilot decides, then the plan, with no hidden stops', () => {
  const {run} = fixture();
  assert.deepEqual(JSON.parse(run('JSON.stringify(STEPS.map(s => s.id))')), [...IDS, 'plan']);
  assert.equal(run('QUESTIONS'), 7);
  assert.equal(run('nextIndex(2)'), 3);    // Home → Selling: how you sell from there comes before what it values
  assert.equal(run('nextIndex(6)'), 7);    // Buying → the plan
  assert.equal(run('cur = 4; backIndex()'), 3);
  assert.equal(run('cur = 0; backIndex()'), 0);
});

test('each fine-tune setting belongs to exactly one step', () => {
  const {run} = fixture();
  const hosts = JSON.parse(run("JSON.stringify(Object.keys(EXTRAS).map(id => [id, hostOf(id).id]))"));
  assert.deepEqual(hosts, [['share', 'area'], ['fleet', 'area'], ['roam', 'area'], ['chain', 'buy'], ['batch', 'sell'], ['ship', 'sell'], ['anyway', 'sell']]);
  assert.equal(run("hostOf('tier').id"), 'tier');
  // Result warnings keep the setting's own name ("Change Teamwork") and open its step.
  assert.match(guide, /\.\.\.Object\.values\(EXTRAS\)\]\.map\(s => \[s\.id, s\.title\]\)/);
});

test('Fine-tune shows what is set now, including a custom saved value, without saving anything', () => {
  const {run, state} = fixture();
  const before = state();
  const sell = run("fineTuneHTML(STEPS.find(s => s.id === 'sell'))");
  assert.match(sell, /<summary>Fine-tune <span class="muted">· Batches: Every 21 days · Own couriers: none<\/span><\/summary>/);
  assert.match(sell, /<legend>How often do you want to sell a batch\?<\/legend>/);
  assert.match(sell, /class="outline on" role="radio" aria-checked="true"\s+data-extra-option="21">Every 21 days/);
  assert.match(sell, /aria-checked="false"\s+data-extra-option="7">Every week/);
  const area = run("fineTuneHTML(STEPS.find(s => s.id === 'area'))");
  assert.match(area, /Planets: Up to 2/);
  assert.match(area, /Expert: how much an extra colony yields/);
  assert.equal(run("fineTuneHTML(STEPS.find(s => s.id === 'tier'))"), '');
  assert.deepEqual(state(), before);
});

test('Teamwork follows the tier from Up to P2 until the pilot chooses it, and Fine-tune at Buying says so', () => {
  const {run} = fixture({cross_character: false, max_tier: 4});
  run('PLANNABLE = 3');
  assert.equal(run('EXTRAS.chain.match(st)'), true);
  assert.match(run("fineTuneHTML(STEPS.find(s => s.id === 'buy'))"), /Teamwork: Yes, they can trade[\s\S]*on right now because your plan may build factories/);
  run('st.cross_character_set = true');
  assert.equal(run('EXTRAS.chain.match(st)'), false);
  run('st.cross_character_set = false; st.max_tier = 2');
  assert.equal(run('EXTRAS.chain.match(st)'), true);   // #553: P2 factories too
  run('st.max_tier = 1');
  assert.equal(run('EXTRAS.chain.match(st)'), false);
  const answers = JSON.parse(run('JSON.stringify(EXTRAS.chain.options.map(o => o.patch))'));
  assert.ok(answers.every(p => p.cross_character_set === true));   // picking Teamwork is the pilot's own choice
});

test('Continue saves a changed fine-tune setting with its step, under its own id', async () => {
  const {run, state, calls} = fixture({guide_step: 3, answered: ['goal', 'cycle', 'home']});
  run("cur = 3; picks.sell = 'courier'; picks.batch = 14; Object.assign(st, SELL.courier, {ship_every_days: 14});");
  await run('save(STEPS[3], 4)');
  assert.equal(calls[0].body.ship_every_days, 14);
  assert.equal(calls[0].body.use_jita, true);
  assert.equal(calls[0].body.guide_step, 4);
  assert.equal(calls[0].body.per_planet, undefined);
  assert.equal(calls[0].body.cross_character, undefined);
  assert.deepEqual(state().answered, ['goal', 'cycle', 'home', 'sell', 'batch']);
  assert.equal(state().saved.ship_every_days, 14);
});

test('your own trip adds Ship and Trip to Selling\'s Fine-tune, and Continue saves a jump freighter (#427)', async () => {
  const {run, calls, state} = fixture({guide_step: 3, answered: ['goal', 'cycle', 'home']});
  const sell = () => run("fineTuneHTML(STEPS.find(s => s.id === 'sell'))");
  assert.doesNotMatch(sell(), /Ship:|What ship do you haul it in/);          // a courier pilot isn't asked
  run("cur = 3; picks.sell = 'self'; Object.assign(st, SELL.self);");
  assert.match(sell(), /Batches: Every 21 days · Ship: Freighter, through gates · Trip: No, charge the trip/);
  assert.doesNotMatch(sell(), /charge the isotopes/);                        // a gate freighter burns none
  run("picks.ship = 'Rhea'; Object.assign(st, EXTRAS.ship.options.find(o => o.id === 'Rhea').patch);");
  assert.match(sell(), /data-extra-option="&quot;anyway_fuel&quot;">Yes, but charge the isotopes/);
  run("picks.anyway = 'anyway'; Object.assign(st, EXTRAS.anyway.options.find(o => o.id === 'anyway').patch);");
  await run('save(STEPS[3], 4)');
  assert.equal(calls[0].body.self_haul_ship, 'Rhea');
  assert.equal(calls[0].body.self_haul_anyway, true);
  assert.equal(calls[0].body.self_haul_anyway_fuel, false);
  assert.equal(calls[0].body.use_self_haul, true);
  assert.deepEqual(state().answered, ['goal', 'cycle', 'home', 'sell', 'batch', 'ship', 'anyway']);
});

test('leaving an unanswered step without Continue drops its fine-tune change too', async () => {
  const {run, state, visits} = fixture({guide_step: 4, answered: ['goal', 'cycle', 'home', 'sell']});
  run('cur = 4; picks.share = 3; st.per_planet = 3;');
  await run('navigate(3)');
  assert.equal(state().st.per_planet, 2);
  assert.equal(state().picks.share, undefined);
  assert.deepEqual(visits, [3]);
});

test('a failed save keeps the saved settings and does not mark the step answered', async () => {
  const {context, run, state} = fixture({answered: ['goal', 'cycle', 'home']});
  context.reply = {error: 'Not saved'};
  run("picks.batch = 7; st.ship_every_days = 7;");
  const before = state();
  await run('save(STEPS[3], 4)');
  assert.deepEqual(state(), before);
});

test('the tracker opens the result once every question is answered, and counts seven questions', () => {
  const {run, $} = fixture({guide_step: 6, answered: IDS});
  run('cur = 6; drawTrack()');
  assert.ok(Math.abs(parseFloat($('track').style['--progress-scale']) - 6 / 7) < 0.001);
  assert.equal($('step-name').textContent, 'Step 7 of 7 · Buying');
  assert.doesNotMatch($('track').innerHTML, /data-i="7"[^>]*locked|locked[^"]*" data-i="7"/);
});

test('Selling\'s Fine-tune lists your own couriers and offers to add one (#428)', () => {
  const {run, state} = fixture({own_couriers: [{id: 'a1', name: 'Fictional freight', pickup: 'Fictional Home', dest: 'Jita 4-4',
    min_fee: 2e6, per_m3: 800, collateral_pct: 1, max_m3: 60000, per_jump: 0, jumps: null, both_ways: true, corp_name: 'Fictional Corp'}]});
  const before = state();
  const sell = run("fineTuneHTML(STEPS.find(s => s.id === 'sell'))");
  assert.match(sell, /Own couriers: Fictional freight<\/span><\/summary>/);
  assert.match(sell, /<legend>Your own couriers<\/legend>/);
  assert.match(sell, /<strong>Fictional freight<\/strong> <span class="muted">· contracts to Fictional Corp<\/span>/);
  assert.match(sell, /Fictional Home ⇄ Jita 4-4: minimum 2\.0M \+ 800 ISK\/m³ \+ 1% of collateral, up to 60,000 m³/);
  assert.match(sell, /data-remove-courier="a1">Remove <span class="eve-name">Fictional freight<\/span>/);
  assert.match(sell, /<form id="own-courier-form">/);
  assert.match(sell, /name="pickup" autocomplete="off" maxlength="100" required spellcheck="false" value="Fictional Home"/);
  assert.match(sell, /href="\/pi\/plan\/assumptions#own-couriers"/);
  // Only Selling hosts it, and drawing it saves nothing.
  assert.doesNotMatch(run("fineTuneHTML(STEPS.find(s => s.id === 'area'))"), /Your own couriers/);
  assert.deepEqual(state(), before);
});

// #499: multiboxed characters fly their rounds together; with one character there's nobody to fly with.
test('Travel range asks whether the characters fly together only when there are several', () => {
  const {run} = fixture();
  const area = "STEPS.find(s => s.id === 'area')";
  assert.deepEqual(JSON.parse(run(`JSON.stringify(extrasOf(${area}).map(x => x.id))`)), ['share', 'roam']);
  run('PLANNABLE = 3');
  assert.deepEqual(JSON.parse(run(`JSON.stringify(extrasOf(${area}).map(x => x.id))`)), ['share', 'fleet', 'roam']);
  assert.equal(run("labelOf(EXTRAS.fleet)"), 'One at a time');
  const html = run(`fineTuneHTML(${area})`);
  assert.match(html, /Flying: One at a time/);
  assert.match(html, /<legend>Do your characters fly their PI rounds together\?<\/legend>/);
  run("Object.assign(st, EXTRAS.fleet.options.find(o => o.id === true).patch)");
  assert.equal(run('st.fly_together'), true);
  assert.equal(run("labelOf(EXTRAS.fleet)"), 'Together (multiboxing)');
});

test('a pilot who rats or roams the travel range says so under Travel range, Fine-tune', () => {
  const {run} = fixture();
  const area = "STEPS.find(s => s.id === 'area')";
  assert.equal(run("labelOf(EXTRAS.roam)"), 'No, PI rounds are trips of their own');
  assert.match(run(`fineTuneHTML(${area})`), /<legend>Are you out in this range anyway\?<\/legend>/);
  run("Object.assign(st, EXTRAS.roam.options.find(o => o.id === true).patch)");
  assert.equal(run('st.rounds_anyway'), true);
  assert.equal(run("labelOf(EXTRAS.roam)"), 'Yes, I’m out there anyway');
});

test('Travel range says what each answer limits and where to set another distance (#360)', () => {
  const {run} = fixture();
  run("globalThis.ADVANCED_URL = '/pi/plan?view=advanced'");
  const area = "STEPS.find(s => s.id === 'area')";
  assert.match(run(`${area}.intro`), /Set <i>Max jumps<\/i> and <i>Max systems<\/i> on the <a href="\/pi\/plan\?view=advanced">Advanced page<\/a>/);
  const blurbs = JSON.parse(run(`JSON.stringify(${area}.options.map(o => o.blurb))`));
  assert.deepEqual(blurbs, ['All colonies in your home system.', 'Up to 3 systems, none more than 3 jumps from home.',
                            'Any number of systems, all within 6 jumps of home.']);
  assert.doesNotMatch(blurbs.join(' '), /No system limit/);
});

test('Selling\'s Fine-tune asks which products you use yourself, and names them once set (#509)', () => {
  const {run} = fixture();
  const sell = "STEPS.find(s => s.id === 'sell')";
  let html = run(`fineTuneHTML(${sell})`);
  assert.match(html, /<legend>Products you use yourself<\/legend>/);
  assert.match(html, /placeholder="e\.g\. Coolant 3000, Mechanical Parts 1500" value=""/);
  assert.doesNotMatch(html, /For yourself:/);              // nothing set: the summary stays as it was
  run("st.keep_products = ['Coolant 3000', 'Robotics 200']");
  html = run(`fineTuneHTML(${sell})`);
  assert.match(html, /· For yourself: Coolant 3000, Robotics 200<\/span><\/summary>/);
  assert.match(html, /value="Coolant 3000, Robotics 200"/);
});
