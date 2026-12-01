const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const render = readFileSync(path.join(__dirname, '../src/astracore/static/js/plan-render.js'), 'utf8');
const helpers = render.slice(render.indexOf('function colonyValueHTML'), render.indexOf('// opts.steps'));
// The row's limit labels (#410), as a global the helpers can read.
const limitedBy = render.slice(render.indexOf('const LIMITED_BY'), render.indexOf('\n', render.indexOf('const LIMITED_BY')))
  .replace('const LIMITED_BY', 'var LIMITED_BY');

function load() {
  const context = {AC: {eveImg: () => '', icon: () => ''}, esc: s => String(s).replace(/</g, '&lt;'), isk: v => `${v} ISK`, num: String};
  vm.createContext(context);
  vm.runInContext(limitedBy, context);
  vm.runInContext(helpers, context);
  return context;
}

test('a feeder says which factory it supplies and never shows a bare 0', () => {
  const {colonyValueHTML} = load();
  const html = colonyValueHTML({value_per_day: 0, value_at_factory: true,
    feeds: [{character: 'Pilot B', product: 'Polyaramids', item: 'Industrial Fibers', units: 120}]});
  assert.match(html, /value counted at the factory/);
  assert.match(html, /→ feeds <span class="pilot"><span class="eve-name">Pilot B<\/span>’s<\/span> Polyaramids factory/);
  assert.doesNotMatch(html, /0 ISK/);
});

test('a character named in a feeds or transfer line wears the portrait of their card', () => {
  const {colonyValueHTML, transfersHTML, pilotIds} = load();
  const ids = pilotIds({characters: [{name: 'Pilot0ne', character_id: 91}, {name: 'PilotOne', character_id: 92}]});
  const feed = colonyValueHTML({value_per_day: 5, feeds: [{character: 'PilotOne', product: 'Coolant', item: 'Water', units: 1}]}, ids);
  assert.match(feed, /feeds <span class="pilot"><img class="pilot-face" src="https:\/\/images\.evetech\.net\/characters\/92\/portrait\?size=32" width="16" height="16" alt="" loading="lazy"><span class="eve-name">PilotOne<\/span>’s<\/span> Coolant factory/);
  const moves = transfersHTML([{from: 'Pilot0ne', to: 'PilotOne', item: 'Water', units_per_day: 3},
                               {from: 'Someone <b>', to: 'PilotOne', item: 'Water', units_per_day: 1}], ids);
  assert.match(moves, /<li><b><span class="pilot"><img class="pilot-face" src="[^"]+\/characters\/92\/portrait[^"]*"/);
  assert.match(moves, /from <span class="pilot"><img class="pilot-face" src="[^"]+\/characters\/91\/portrait/);
  // a name the plan doesn't list (an older saved plan) keeps its text, escaped, without a broken image
  assert.match(moves, /from <span class="pilot"><span class="eve-name">Someone &lt;b><\/span><\/span>/);
  assert.equal(transfersHTML([], ids), '');
  // the portrait never ends one line with its name on the next (narrow cells, 375 px)
  const css = readFileSync(path.join(__dirname, '../src/astracore/static/css/plan.css'), 'utf8');
  assert.match(css, /^\.pilot \{ white-space: nowrap; \}$/m);
});

test('colony notes combine upkeep and planning notes in one closed disclosure with escaped text', () => {
  const {colonyNotesHTML} = load();
  const html = colonyNotesHTML({upkeep: {issues: ['Storage fills before the next visit.']},
    notes: ['Shared hotspot: counted at 70% yield.', '<img src=x onerror=alert(1)>']});
  assert.match(html, /^<details><summary class="warn">.*Colony notes \(3\)<\/summary>/);
  assert.doesNotMatch(html, /<details[^>]*\bopen\b|<img/);
  assert.match(html, /<li class="warn">Storage fills before the next visit\.<\/li>/);
  assert.match(html, /<li class="warn">Shared hotspot: counted at 70% yield\.<\/li>/);
  assert.match(html, /&lt;img src=x/);
  assert.equal((html.match(/<li /g) || []).length, 3);
});

test('old plans and colonies without notes have no empty disclosure', () => {
  const {colonyNotesHTML} = load();
  assert.equal(colonyNotesHTML({}), '');
  assert.equal(colonyNotesHTML({notes: [], upkeep: {issues: []}}), '');
  assert.match(colonyNotesHTML({notes: ['Keep this note.']}), /Colony notes \(1\)/);
});

test('a priced feeder keeps its value; old saved plans without feeds still render', () => {
  const {colonyValueHTML} = load();
  assert.match(colonyValueHTML({value_per_day: 5000, value_at_factory: false,
    feeds: [{character: 'A', product: 'Coolant', item: 'Water', units: 10}]}), /^5000 ISK<br>.*feeds <span class="pilot"><span class="eve-name">A<\/span>’s<\/span> Coolant factory/);
  assert.equal(colonyValueHTML({value_per_day: 0}), '0 ISK');
  assert.equal(colonyValueHTML({value_per_day: 0, value_at_factory: true, feeds: []}), '0 ISK');
});

test('transfers are grouped per receiving character', () => {
  const {transfersHTML} = load();
  const html = transfersHTML([
    {from: 'A', to: 'C', item: 'Water', units_per_day: 10},
    {from: 'B', to: 'C', item: 'Biofuels', units_per_day: 20},
    {from: 'C', to: 'A', item: 'Coolant', units_per_day: 5}]);
  assert.equal((html.match(/<li>/g) || []).length, 2);
  const who = n => `<span class="pilot"><span class="eve-name">${n}</span></span>`;
  assert.ok(html.includes(`<b>${who('C')}</b> receives `) && html.includes(`10 Water/day from ${who('A')}`) &&
    html.includes(`20 Biofuels/day from ${who('B')}`));
  assert.equal(transfersHTML([]), '');
  assert.equal(transfersHTML(undefined), '');
});

const LABELS = [['poor', 0.6], ['average', 1], ['good', 1.25], ['rich', 1.5]];

function demandRow(fields = {}) {
  const context = {window: {}};
  vm.createContext(context);
  vm.runInContext(readFileSync(path.join(__dirname, '../src/astracore/static/js/fmt.js'), 'utf8'), context);
  context.AC = context.window.AC;
  context.AC.eveImg = () => '';
  context.esc = context.AC.esc;
  context.num = context.AC.num;
  vm.runInContext(render.slice(render.indexOf('// Say it once'), render.indexOf('// opts.steps')), context);
  vm.runInContext(render.slice(render.indexOf('const DEMAND_STATUS')), context);
  return context.renderDemand({capture: [0.1, 0.3], books_at: 0, rows: [{
    item: 'Fictional PI product', tier: 2, market_label: 'Jita sell orders', side: 'sell',
    status: 'unknown', per_day: 10, qty: 70, history: {days: 7, window: 7, avg_volume: 100},
    horizon_days: [1, 2], ...fields,
  }]});
}

test('legacy demand rows omit unavailable optional percentages but keep trade and selling information', () => {
  for (const value of [undefined, null, NaN, Infinity, -Infinity, '0', '']) {
    const html = demandRow({volume_share: value, price_uncertainty_pct: value});
    assert.doesNotMatch(html, /plan =|price moved/);
    assert.match(html, /7\/7 days with trades/);
    assert.match(html, /est\. 1\.0–2\.0 days/);
  }
});

test('demand percentages retain numeric zero and normal measured values', () => {
  const zero = demandRow({volume_share: 0, price_uncertainty_pct: 0});
  assert.match(zero, /plan = 0%/);
  assert.match(zero, /price moved ±0%/);
  const measured = demandRow({volume_share: 0.25, price_uncertainty_pct: 12.5});
  assert.match(measured, /plan = 25%/);
  assert.match(measured, /price moved ±12\.5%/);
});

test('each plan row offers what an in-game scan showed, and says where its richness comes from now', () => {
  const {richnessHTML} = load();
  const estimate = richnessHTML({planet_id: 4001, planet: 'Gas <I>', richness: 1.2}, LABELS);
  assert.match(estimate, /data-richness-planet="4001"/);
  assert.match(estimate, /aria-label="Richness of Gas &lt;I> as scanned in game"/);
  assert.match(estimate, /<option value="" selected>Richness 1.2× \(estimate\)<\/option><optgroup label="Scanned in game">/);
  assert.match(estimate, /<option value="1.5">Scanned: rich \(1.5×\)<\/option>/);
  assert.equal((estimate.match(/ selected/g) || []).length, 1);

  const measured = richnessHTML({planet_id: 1, planet: 'X', richness: 0.9, richness_source: 'extractors'}, LABELS);
  assert.match(measured, /<option value="" selected>Richness 0.9× \(your extractors\)/);

  const scanned = richnessHTML({planet_id: 1, planet: 'X', richness: 1.25, richness_source: 'scan'}, LABELS);
  assert.match(scanned, /<option value="1.25" selected>Scanned: good/);
  assert.match(scanned, /<option value="">Back to the estimate/);

  const typed = richnessHTML({planet_id: 1, planet: 'X', richness: 1.3, richness_source: 'scan'}, LABELS);
  assert.match(typed, /<option value="1.3" selected>Scanned: 1.3×<\/option><\/optgroup>/);   // an older custom value stays

  assert.equal(richnessHTML({planet: 'old plan without ids', richness: 1}, LABELS), '');
  assert.equal(richnessHTML({planet_id: 1, planet: 'X', richness: 1}, []), '');
});

test('"Never produce" lists the products of the plan and the ones already left out', () => {
  const {neverProduceHTML} = load();
  const html = neverProduceHTML({never_produce: ['Oxygen'], colonies: [
    {product: 'Coolant', tier: 2}, {product: 'Water', tier: 1}, {product: 'Water', tier: 1}, {product: 'Bacteria', tier: 1}]});
  const boxes = [...html.matchAll(/data-never="([^"]+)"( checked)?/g)].map(m => m[1] + (m[2] ? '*' : ''));
  assert.deepEqual(boxes, ['Bacteria', 'Water', 'Coolant', 'Oxygen*']);
  assert.match(html, /untick one to allow it again/);
  assert.doesNotMatch(neverProduceHTML({colonies: [{product: 'Water', tier: 1}]}), /untick/);
  assert.equal(neverProduceHTML({colonies: []}), '');
});

test('ticking and unticking keeps the stored list of names', () => {
  const {toggledNever} = load();
  assert.deepEqual([...toggledNever(['Water'], 'Coolant', true)], ['Water', 'Coolant']);
  assert.deepEqual([...toggledNever(['water', 'Coolant'], 'Water', false)], ['Coolant']);   // typed lists match too
  assert.deepEqual([...toggledNever(['Water'], 'Water', true)], ['Water']);
  assert.deepEqual([...toggledNever(undefined, 'Water', true)], ['Water']);
});

test('a sell-order batch states its price, fees, instant alternative and slower turnaround', () => {
  const {sellOrdersHTML} = load();
  const so = {market: 'Jita 4-4', sales_tax_pct: 3.6, broker_fee_pct: 1.5, days: [2.5, 7.4],
              items: [{item: 'Robotics', list_price: 80000, net: 75920, instant: 70000},
                      {item: '<b>x</b>', list_price: 10, net: 9, instant: null}]};
  const html = sellOrdersHTML({channel: 'jita_sell', sell_orders: so, contract: {type: 'Courier'}});
  assert.match(html, /<b>Sell-order price<\/b> in Jita 4-4/);
  assert.match(html, /3\.6% sales tax and 1\.5% broker fee/);
  assert.match(html, /Robotics: list at 80000 → 75920 net <span class="muted">\(instant sale 70000\)<\/span>/);
  assert.match(html, /once the courier arrives \(about 3 days\), the orders take est\. 2\.5–7\.4 days to sell/);
  assert.match(html, /&lt;b>x/);
  assert.doesNotMatch(html, /instant sale null/);
  // listed at the hub itself: no courier wait, and no estimate without trade history
  const here = sellOrdersHTML({channel: 'jita_sell', sell_orders: {...so, days: null}});
  assert.doesNotMatch(here, /courier/);
  assert.match(here, /the orders take an unknown time to sell/);
  assert.equal(sellOrdersHTML({channel: 'jita_buy'}), '');
});

test('the result reconciles what the batches pay out with the plan figure (#246)', () => {
  const {incomeCheckHTML} = load();
  assert.equal(incomeCheckHTML({}), '');
  const html = incomeCheckHTML({income_check: {paid: 94e6, plan: 80e6, customs: 5e6, inputs: 10e6, held: 5e6, other: -4e6}});
  assert.match(html, /^<p class="muted text-small income-check">Paid out ≈ 94000000 ISK ISK\/day from the batches below, against the 80000000 ISK ISK\/day above: /);
  assert.match(html, /after customs \(5000000 ISK\) and bought inputs \(10000000 ISK\), which you pay apart from the batches/);
  assert.match(html, /5000000 ISK ISK\/day sits in held-back batches/);
  assert.match(html, /courier minimum fees, batch routing and rounding −4000000 ISK\.<\/p>$/);
  const same = incomeCheckHTML({income_check: {paid: 80.1e6, plan: 80e6, customs: 0, inputs: 0, held: 0, other: 0.1e6}});
  assert.match(same, /about the same as the 80000000 ISK ISK\/day above\.<\/p>$/);
});

test('isotopes for a trip that only brings inputs are paid apart from the batches (#448)', () => {
  const {incomeCheckHTML} = load();
  const html = incomeCheckHTML({income_check: {paid: 90e6, plan: 74e6, customs: 0, inputs: 0, held: 0, fuel: 16e6, other: 0}});
  assert.match(html, /after isotopes for the trip that brings inputs \(16000000 ISK\), which you pay apart from the batches\.<\/p>$/);
  assert.doesNotMatch(incomeCheckHTML({income_check: {paid: 80e6, plan: 80e6, customs: 0, inputs: 0, held: 0, other: 0}}), /isotopes/);
});

test('the inputs intro says how the inputs really arrive: courier, your own trip, home, or nothing for a mix', () => {
  const context = load();
  Object.assign(context, {HELP: {}, GLOSSARY: ''});
  context.AC.helpFor = () => '';
  const plan = channels => ({hub: 'Fictional home', selling: {origin: 'Fictional pickup'}, totals: {buy_isk_per_day: 1, capital_isk: 1},
    bought: channels.map((ch, i) => ({item: `Fictional P${i}`, tier: 1, units_per_day: 1, sources: [{channel: ch, units_per_day: 1}]}))});
  const intro = channels => context.boughtHTML(plan(channels)).match(/inputs from the market([^.]*)\./)[1];
  assert.equal(intro(['amarr_order', 'jita']), ', priced with the courier to Fictional pickup');
  assert.equal(intro(['jita_self', 'amarr_order_self']), ', bought at the trade hub and hauled in yourself');
  assert.equal(intro(['local']), ', bought on the home market');
  assert.equal(intro(['jita_self', 'amarr']), '');            // a mix: each row's Where says how it arrives
  assert.doesNotMatch(context.boughtHTML(plan(['jita_self'])), /courier/);
});

test('the inputs intro states the pilot’s own budget, no limit included (#543)', () => {
  const context = load();
  Object.assign(context, {HELP: {}, GLOSSARY: ''});
  context.AC.helpFor = () => '';
  const plan = buying => ({hub: 'H', buying, totals: {buy_isk_per_day: 1, capital_isk: 2},
    bought: [{item: 'Fictional P1', tier: 1, units_per_day: 1, sources: [{channel: 'jita', units_per_day: 1}]}]});
  assert.match(context.boughtHTML(plan({enabled: true, budget_isk: 5e9})), /\(your budget: 5000000000 ISK\)/);
  assert.match(context.boughtHTML(plan({enabled: true, budget_isk: 0})), /\(your budget: no limit\)/);
  assert.doesNotMatch(context.boughtHTML(plan({})), /your budget/);   // older plans without the answer
});

test('products no courier pays to ship are named apart from held-back batches, not as paying out later', () => {
  const {incomeCheckHTML} = load();
  const html = incomeCheckHTML({income_check: {paid: 0, plan: -33e6, customs: 9e6, inputs: 24e6, held: 0, fuel: 0, unpaid: 74e6, other: 0}});
  assert.match(html, /74000000 ISK ISK\/day of products no courier pays to ship isn't counted in either/);
  assert.doesNotMatch(html, /held-back/);
  assert.doesNotMatch(incomeCheckHTML({income_check: {paid: 80e6, plan: 80e6, customs: 0, inputs: 0, held: 0, other: 0}}), /no courier/);
});

test('richness on the result is one short button until opened, labelled like the picker', () => {
  const {richnessToggleHTML, richnessLabel} = load();
  const LABELS = [['poor', 0.6], ['average', 1], ['good', 1.25], ['rich', 1.5]];
  const html = richnessToggleHTML({planet_id: 4001, planet: 'Gas <I>', richness: 1.22}, LABELS);
  assert.match(html, /<button type="button" class="rich-toggle[^"]*" data-richness-open="4001"/);
  // two unbreakable parts, so a narrow Planet cell wraps the label between them, never past the cell's edge
  assert.match(html, /><span>Richness 1\.22×<\/span> <span>\(estimate\)<\/span><\/button>$/);
  assert.match(html, /aria-label="Gas &lt;I>: Richness 1\.22× \(estimate\)\. Set what the in-game scan showed"/);
  assert.doesNotMatch(html, /Not scanned/);
  assert.doesNotMatch(html, /<option|<select/);
  const scanned = richnessToggleHTML({planet_id: 1, planet: 'X', richness: 1.25, richness_source: 'scan'}, LABELS);
  assert.match(scanned, /><span>Richness good, 1\.25×<\/span> <span>\(scanned\)<\/span><\/button>$/);
  const css = readFileSync(path.join(__dirname, '../src/astracore/static/css/plan.css'), 'utf8');
  assert.match(css, /\.rich-toggle > span \{ white-space: nowrap; \}/);
  // icons count at their fixed size when a table sizes its columns (max-width: 100% would count them as 0 px)
  assert.match(css, /\.who \.cellimg > img, \.pilot-face \{ max-width: none; flex: none; \}/);
  assert.equal(richnessLabel({richness: 1.25, richness_source: 'scan'}, LABELS), 'Richness good, 1.25× (scanned)');
  assert.equal(richnessLabel({richness: 1.3, richness_source: 'scan'}, LABELS), 'Richness 1.3× (scanned)');
  assert.equal(richnessLabel({richness: 0.9, richness_source: 'extractors'}, LABELS), 'Richness 0.9× (your extractors)');
  assert.equal(richnessToggleHTML({planet: 'old plan without ids', richness: 1}, LABELS), '');
});

test('legacy regional demand never presents its depth as verified buyers at the drop-off', () => {
  const html = demandRow({channel: 'local_buy', market: 'home', side: 'buy', status: 'ok',
    immediate: {filled: 70, short: 0, avg_net: 100, quoted_net: 100, levels: 1}});
  assert.match(html, /<a class="est-tag" href="#plan-assumptions"[^>]*>Buyer location unverified<\/a>/);
  assert.doesNotMatch(html, /Enough buyers/);
});

test('legacy local batches replace stored instant claims without changing historical values', () => {
  const context = {AC: {helpFor: () => ''}, HELP: {}, GLOSSARY: '', SETTINGS_URL: '',
    esc: String, isk: String, num: String, m3: String, incomeCheckHTML: () => '',
    sellOrdersHTML: () => '', renderDemand: () => ''};
  vm.createContext(context);
  vm.runInContext(render.slice(render.indexOf('const HOME_SALE_CAVEAT'), render.indexOf('// opts.steps')), context);
  vm.runInContext(render.slice(render.indexOf('function renderSelling('), render.indexOf('// Can the output')), context);
  const batch = {channel: 'local_buy', label: 'Sell to home-market buy orders', speed: 'instant', items: {}, net: 123, m3: 10};
  const html = context.renderSelling({selling: {dropoff: 'Example', every_days: 7, net_per_cycle: 123, batches: [batch]},
    taxes: {}, channels: []});
  assert.match(html, /Home-market estimate \(buyer unverified\)/);
  assert.match(html, /verify buyer first/);
  assert.match(html, /<a class="est-tag" href="#plan-assumptions"[^>]*>buyer unverified<\/a>/);
  assert.doesNotMatch(html, /station or structure access/);   // said once, in the Assumptions strip (#368)
  assert.doesNotMatch(html, /instant/);
  assert.equal(batch.net, 123);
  assert.equal(batch.speed, 'instant');
});

// Say it once (#368): the home-sale caveat is printed in full exactly once per result.
test('the home-sale caveat appears once: in Assumptions, with short tags elsewhere', () => {
  const CAVEAT = 'Unverified regional estimate: confirm an actual buyer’s location. Delivery time, fuel and loss risk are not priced.';
  const context = {window: {}, PLAN_DATA: {home_sale_note: CAVEAT}};
  vm.createContext(context);
  vm.runInContext(readFileSync(path.join(__dirname, '../src/astracore/static/js/fmt.js'), 'utf8'), context);
  Object.assign(context, {AC: Object.assign(context.window.AC, {eveImg: () => '', icon: () => '', helpFor: () => ''}),
    HELP: {}, GLOSSARY: '', SETTINGS_URL: '', isk: String, m3: String, incomeCheckHTML: () => '', sellOrdersHTML: () => ''});
  context.esc = context.AC.esc; context.num = context.AC.num;
  vm.runInContext(render.slice(render.indexOf('function planUsesExtraction('), render.indexOf('// The 0.5×')), context);
  vm.runInContext(render.slice(render.indexOf('// Say it once'), render.indexOf('// opts.steps')), context);
  vm.runInContext(render.slice(render.indexOf('function renderSelling('), render.indexOf('// Can the output')), context);
  vm.runInContext(render.slice(render.indexOf('const DEMAND_STATUS')), context);
  const res = {colonies: [{kind: 'miner'}], yield: {head_yield: 1000},
    selling: {dropoff: 'Example', every_days: 7, net_per_cycle: 1, batches: [{channel: 'local_buy', items: {}, net: 1, m3: 1}]},
    taxes: {}, channels: [], demand: {capture: [0.1, 0.3], books_at: 0, rows: [
      {item: 'A', tier: 1, market_label: 'Home', channel: 'local_buy', market: 'home', side: 'buy', status: 'ok', per_day: 1, qty: 7,
       advice: CAVEAT + ' Buyers may not refill fast enough.', immediate: {filled: 7, short: 0, avg_net: 1, quoted_net: 1, levels: 1}},
      {item: 'B', tier: 1, market_label: 'Home', channel: 'local_buy', market: 'home', side: 'buy', status: 'ok', per_day: 1, qty: 7,
       immediate: {filled: 7, short: 0, avg_net: 1, quoted_net: 1, levels: 1}}]}};
  const html = context.assumptionsHTML(res) + context.renderSelling(res);
  assert.equal(html.split('Delivery time, fuel and loss risk are not priced').length - 1, 1);
  assert.match(html, /id="plan-assumptions"/);
  assert.match(html, /Yield is an estimate/);
  assert.match(html, /Buyers may not refill fast enough\./);   // legacy advice keeps its own words
  assert.ok((html.match(/class="est-tag"/g) || []).length >= 3);
  // #475: the round trips to a courier pickup are said once, under How you get paid
  assert.doesNotMatch(html, /stage-trip/);
  const staged = context.renderSelling({...res, stage_trip: {pickup: 'Fictional pickup', every_days: 7, out_m3: 100, in_m3: 50,
    text: '≈ 2 trips of 8 jumps a week in a freighter'}});
  assert.equal(staged.split('≈ 2 trips of 8 jumps a week in a freighter').length - 1, 1);
  assert.match(staged, /Take the goods to Fictional pickup and collect bought inputs there: .* \(about 100 out and 50 back every 7 days\), counted in your time\./);
  // #473: a batch no courier pays for shows why, and no contract to make or pickup to move it to
  const contract = {type: 'Courier', assign_to: 'Fictional Freight', from: 'Fictional pickup', to: 'Jita', reward: 5000000,
    collateral: 1125408, expiration: '7 days', completion: '3 days', move_first: 'Move it to Fictional pickup first.'};
  const unpaid = {channel: 'jita_buy', label: 'Courier → Jita', speed: '~3 days', items: {}, m3: 112, net: -4e6, hold: true,
    unpaid: true, note: 'No courier pays for this batch.', contract};
  const shown = context.renderSelling({...res, selling: {...res.selling, batches: [unpaid]}});
  assert.match(shown, /no courier pays/);
  assert.match(shown, /No courier pays for this batch\./);
  assert.doesNotMatch(shown, /Contract: Courier|5000000|Move it to Fictional pickup/);
  const held = context.renderSelling({...res, selling: {...res.selling, batches: [{...unpaid, unpaid: false}]}});
  assert.match(held, /Contract: Courier/);
  assert.match(held, /expires in 7 days, 3 days to complete/);
  // #546: a batch split into several contracts says what to type into each one
  const split = context.renderSelling({...res, selling: {...res.selling, batches: [{...unpaid, unpaid: false, hold: false,
    contract: {...contract, reward: 105000000, collateral: 3260000000, contracts_needed: 3,
               each: {reward: 35000000, collateral: 1086666667, volume: 51333.3}}}]}});
  assert.match(split, /3 contracts, each 51333\.3 with reward <b>[^<]+<\/b> and collateral <b>[^<]+<\/b> \([^)]+ reward in all\)/);
  assert.doesNotMatch(split, /split into/);
});

// #432: a saved trip to Jita and Amarr names both hubs and counts two trips, not two freighter loads.
test('the own-trip assumption names every hub trip', () => {
  const context = {m3: v => `${v} m³`, num: String, isk: String};
  vm.createContext(context);
  vm.runInContext(render.slice(render.indexOf('const SELF_HAUL_CAVEAT'), render.indexOf('// Plans saved before #368')), context);
  const hubs = [{hub: 'Jita', jumps: 42, out_m3: 24444, in_m3: 0, trips: 1}, {hub: 'Amarr', jumps: 33, out_m3: 0, in_m3: 183622, trips: 1}];
  const old = context.selfHaulCaveat({self_haul_trip: {hub: 'Amarr', jumps: 33, trip_m3: 183622, trips: 2, every_days: 7,
    minutes_per_week: 255, isk_per_day: 0, hubs}});
  assert.match(old, /^Your own trip to the trade hub \(Jita, 42 jumps each way; Amarr, 33 jumps each way\)/);
  assert.match(old, /\(2 round trips: Jita and Amarr\)/);
  assert.doesNotMatch(old, /freighter loads/);
  assert.equal(context.selfHaulCaveat({self_haul_trip: {priced: 'Priced as your own freighter trip.'}}), 'Priced as your own freighter trip.');
});

test('a character whose colonies share one upkeep rhythm says it once', () => {
  const context = {num: String, m3: v => `${v} m³`};
  vm.createContext(context);
  vm.runInContext(render.slice(render.indexOf('// One "restart every'), render.indexOf('// opts.steps')), context);
  const miner = days => ({kind: 'miner', upkeep: {visit_every_days: days, restart_every_days: 3, capacity_m3: 100}});
  assert.ok(context.sharedUpkeep([miner(20), miner(20)]));
  assert.equal(context.sharedUpkeep([miner(20), miner(30)]), null);
  assert.equal(context.sharedUpkeep([]), null);
  // restarts work from anywhere; collecting the products is what needs a visit (#481)
  assert.equal(context.upkeepLine(miner(20)), 'restart every 3 days · collect at least every 20 days: 100 m³ storage');
  assert.equal(context.upkeepLine({kind: 'factory', upkeep: {visit_every_days: 2, restart_every_days: null, capacity_m3: 100}}),
    'restock every 2 days: 100 m³ storage');
  // a plan saved before keeps its old line
  assert.equal(context.upkeepLine({kind: 'miner', upkeep: {visit_every_days: 2, capacity_m3: 100}}),
    'visit every 2 days · 100 m³ buffer');
});

// #542: a feeder is emptied as often as the factory it feeds is restocked, and its line says why.
test('a feeder collects at its factory\'s rhythm and says which factory', () => {
  const context = {num: String, m3: v => `${v} m³`, esc: s => String(s).replace(/</g, '&lt;')};
  vm.createContext(context);
  vm.runInContext(render.slice(render.indexOf('// One "restart every'), render.indexOf('// opts.steps')), context);
  const feeder = {kind: 'miner', upkeep: {visit_every_days: 3.1, restart_every_days: 3, capacity_m3: 22000,
                                          why: 'feeds Pilot <B>’s Polyaramids factory'}};
  assert.equal(context.upkeepLine(feeder),
    'restart every 3 days · collect every 3.1 days (feeds Pilot &lt;B>’s Polyaramids factory): 22000 m³ storage');
  const chain = {kind: 'factory', upkeep: {visit_every_days: 2, restart_every_days: null, capacity_m3: 100, why: 'feeds C’s Coolant factory'}};
  assert.equal(context.upkeepLine(chain), 'restock every 2 days (feeds C’s Coolant factory): 100 m³ storage');
});

// Market demand as figures (#369): a share bar, a day-count strip, price levels walked and the reason behind a disclosure.
test('market demand rows draw the share, trading days and price levels as figures', () => {
  const html = demandRow({side: 'buy', status: 'thin', volume_share: 0.55, history: {days: 14, window: 30, avg_volume: 50550},
    per_day: 27565, qty: 192956, visible_units: 984579, advice: 'Buyers may not refill fast enough.',
    immediate: {filled: 192956, short: 0, avg_net: 480, quoted_net: 575, levels: 3}});
  assert.match(html, /<svg class="meter bad"[^>]*role="img" aria-label="Plan output 27,565\/day against 50,550 traded\/day">.*<rect class="fill" width="55\.0" height="6"\/><\/svg>/);
  assert.doesNotMatch(html, /style="/);   // the CSP blocks inline style attributes
  assert.equal((html.match(/<i class="on"><\/i>/g) || []).length, 5);    // 14 of 30 days → 5 of 10 segments
  assert.match(html, /14\/30 days with trades/);
  assert.match(html, /class="levels"[^>]*aria-label="3 price levels"/);
  assert.match(html, /<span class="status-pill warn">Thin market<\/span>/);
  assert.match(html, /<details class="demand-why"><summary[^>]*>Why<\/summary><p[^>]*>Buyers may not refill fast enough\.<\/p><\/details>/);
  assert.doesNotMatch(demandRow({side: 'buy', immediate: {filled: 70, short: 0, avg_net: 1, quoted_net: 1, levels: 1}}), /class="levels"/);
});

test('a storage-bound factory explains its pace instead of blaming inputs (#406)', () => {
  const {paceHTML} = load();
  const text = 'runs at 34% of full speed: one 3-day load fills its 10,000 m³. Stocked, the plants finish it in about 1.0 days, then wait.';
  const bound = paceHTML({utilisation: 0.34, upkeep: {pace: {storage_bound: true, text}}});
  assert.match(bound, /fills its 10,000 m³/);
  assert.doesNotMatch(bound, /limited by inputs/);
  assert.match(paceHTML({utilisation: 0.5, upkeep: {pace: {storage_bound: false}}}), /runs at 50% \(limited by inputs\)/);
  assert.equal(paceHTML({utilisation: 1}), '');
});

test('a factory row below full speed names the cap that binds, not always inputs (#410)', () => {
  const {paceHTML} = load();
  const row = limit => paceHTML({utilisation: 0.2, limit, upkeep: {pace: {storage_bound: false}}});
  assert.match(row('storage'), /runs at 20% \(limited by launchpad space\)/);
  assert.match(row('thin_book'), /\(limited by what the market sells\)/);
  assert.match(row('budget'), /\(limited by your input budget\)/);
  assert.match(row(undefined), /\(limited by inputs\)/);   // plans saved before #410
  // a storage-bound pace (#406) keeps its own explanation
  assert.match(paceHTML({utilisation: 0.34, limit: 'storage', upkeep: {pace: {storage_bound: true, text: 'runs at 34% of full speed'}}}),
    /runs at 34% of full speed/);
});

// Every character card has the same layout: a card whose colonies are all miners keeps the "Needs / day" column
// and the per-row visit lines of the others, instead of moving its upkeep into its header.
function renderPlan(res) {
  const listeners = {addEventListener() {}};
  const data = {richness_labels: [['good', 1.25]], help_answers: {upkeep: {label: 'Upkeep?', text: 'u', more: 'restock'},
    richness: {label: 'Richness?', text: 'r', more: 'richness'}}};
  const context = {
    document: {...listeners, getElementById: () => ({textContent: JSON.stringify(data)})},
    window: listeners, EXPORT: '/x', EXPORT_Q: '', WAYPOINT_CHARS: [],
    esc: s => String(s).replace(/</g, '&lt;'), isk: v => `${v} ISK`, num: String, m3: v => `${v} m³`, count: String,
    AC: {eveImg: () => '', planetImg: () => '', structureImg: () => '', icon: () => '', helpFor: () => '',
      externalLink: (u, t) => t, planWarningsHTML: () => '', tierHelp: () => null,
      helpPartsFor: a => (a ? {button: `<button data-help="${a.more}">?</button>`, answer: `<span data-answer="${a.more}"></span>`}
        : {button: '', answer: ''})},
  };
  vm.createContext(context);
  vm.runInContext(render + ';this.planHTML = planHTML;', context);
  return context.planHTML(res);
}

test('all character cards share one layout, also a card of miners only', () => {
  const upkeep = (days, m3) => ({visit_every_days: days, capacity_m3: m3});
  const miner = (id, n) => ({character_id: id, planet: `M${n}`, planet_id: n, planet_type: 'Gas', security: -0.5, richness: 1.2,
    kind: 'miner', tier: 1, p0: ['Noble Gas'], template: 't', out_per_day: {Oxygen: 10}, in_per_day: {}, value_per_day: 1,
    upkeep: upkeep(3, 22000), action: 'new'});
  const factory = {character_id: 1, planet: 'F1', planet_id: 9, planet_type: 'Barren', security: -0.5, richness: 1.2, kind: 'factory',
    tier: 2, p0: [], template: 'f', out_per_day: {Coolant: 5}, in_per_day: {Water: 40}, value_per_day: 2, upkeep: upkeep(3.7, 10000),
    action: 'new', utilisation: 1};
  const res = {totals: {}, hub: 'H', templates_needed: [], removals: [], transfers: [], channels: [],
    characters: [{character_id: 1, name: 'Mixed', used: 2, slots: 6}, {character_id: 2, name: 'MinersOnly', used: 2, slots: 6}],
    colonies: [miner(1, 1), factory, miner(2, 2), miner(2, 3)]};
  const cards = renderPlan(res).split('<div class="who">').slice(1);
  assert.equal(cards.length, 2);
  // #543: templates the zip can't include are said next to its button, never lost silently
  assert.doesNotMatch(renderPlan(res), /not downloaded/);
  assert.match(renderPlan({...res, templates_needed: ['a.json', 'b.json'], templates_missing: ['b.json']}),
    /Templates for this plan \(2\)<\/a><span class="warn">1 not downloaded: the zip’s README links them on DalShooth’s GitHub<\/span>/);
  for (const card of cards) {
    assert.match(card, /<th>Needs \/ day<\/th>/);
    assert.doesNotMatch(card.slice(0, card.indexOf('</div>')), /visit every/);       // never in a header
    assert.equal((card.match(/visit every 3 days · 22000 m³ buffer/g) || []).length,
                 (card.match(/data-richness-open/g) || []).length);                // one line per miner row
    assert.match(card, /<th>Planet<button data-help="richness">\?<\/button><\/th>/);   // the richness "?" once per table
  }
  assert.match(cards[0], /restock every 3.7 days · 10000 m³ buffer/);
  assert.equal((cards[0].match(/data-richness-open/g) || []).length, 1);           // the factory has no richness to set
  // when every colony of the plan shares its upkeep, each header says it once, on every card alike
  const same = renderPlan({...res, colonies: [miner(1, 1), miner(2, 2)]}).split('<div class="who">').slice(1);
  for (const card of same) {
    assert.match(card.slice(0, card.indexOf('</div>')), /visit every 3 days · 22000 m³ buffer/);
    assert.doesNotMatch(card, /Needs \/ day/);
  }
  // plans since #481 tell restarts (from anywhere) from the visits to collect: the same shared header, new line
  const fresh = (id, n) => ({...miner(id, n), upkeep: {visit_every_days: 30, restart_every_days: 3, capacity_m3: 22000}});
  for (const card of renderPlan({...res, colonies: [fresh(1, 1), fresh(2, 2)]}).split('<div class="who">').slice(1))
    assert.match(card.slice(0, card.indexOf('</div>')), /restart every 3 days · collect at least every 30 days: 22000 m³ storage/);
});

test('the "Where" to buy column keeps a readable width in its scroll box, on the plan and on Operate', () => {
  const css = readFileSync(path.join(__dirname, '../src/astracore/static/css/astracore.css'), 'utf8');
  assert.match(css, /^td\.where \{ min-width: 12rem; \}$/m);
  assert.match(render, /<td class="where">\$\{esc\(r\.where \|\| '–'\)\}<\/td>/);
  const operate = readFileSync(path.join(__dirname, '../src/astracore/modules/pi/templates/pi/operate.html'), 'utf8');
  assert.equal((operate.match(/<td class="where">\{\{ buy_where\(/g) || []).length, 3);
  assert.doesNotMatch(operate, /<td>\{\{ buy_where\(/);
});
