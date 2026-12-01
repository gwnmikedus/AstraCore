// The plan result, shared by the guided (js/guide.js) and the advanced (js/planner.js) plan views.
// Loaded as a classic script before the page's own script, so its functions and constants are page globals.
// Needs isk(), num(), m3(), count(), esc() (from AC, declared by the page script), AC.planWarningsHTML
// (js/plan-warnings.js), AC.printChecklist (js/print-checklist.js), API, EXPORT, EXPORT_Q (which plan the export
// links download), SETTINGS_URL and WAYPOINT_CHARS (page script). The "?" answers need AC.helpFor (js/help.js)
// and AC.tierHelp (js/plan-help.js).
// Server data comes from the page's <script type="application/json" id="plan-data"> block.
const PLAN_DATA = JSON.parse(document.getElementById('plan-data').textContent);
const HELP = PLAN_DATA.help_answers || {};   // glossary.answers(): {key: {label, text, more}}
const GLOSSARY = PLAN_DATA.glossary_url || '/pi/glossary';
const RICHNESS = PLAN_DATA.richness_labels || [];   // routes.RICHNESS_LABELS: [[scan label, multiplier], ...]
const TEMPLATE_REPO = PLAN_DATA.template_repo || '';   // DalShooth's template repository
// What holds a factory row below full speed: its `limit` (planner/dropouts.py row_limit, #410).
const LIMITED_BY = {storage: 'launchpad space', thin_book: 'what the market sells', budget: 'your input budget', inputs: 'inputs'};
// The page decides what a change on the result means: the guided setup saves and replans, the Advanced
// view previews. onNeverProduce(names) and onRichnessSaved() are defined by each page.
let NEVER = [];

function planUsesExtraction(res) {
  if (typeof res.totals?.miners === 'number') return res.totals.miners > 0;
  const colonies = res.colonies || [];
  return !colonies.length || colonies.some(c => c.kind !== 'factory');
}

// Extraction guidance applies to miners; factory-only plans depend on their inputs and selling route.
function yieldHeadline(res) {
  if (!planUsesExtraction(res)) {
    const factories = res.totals?.factories || (res.colonies || []).filter(c => c.kind === 'factory').length;
    return factories ? `<li><b>Factory inputs and restocking.</b> Keep inputs stocked. Check input prices and availability,
      restock timing, working capital, selling markets and transport assumptions.</li>` : '';
  }
  const y = res.yield || {};
  if (y.calibrated || !y.head_yield) return '';
  return `<li><b>Yield is an estimate</b> (${num(y.head_yield)} P0/h per extractor head) until your extractors run, and ISK scales with it.
    Build 2–3 colonies and refresh: the plan then calibrates itself from your real extractors.${AC.helpFor(HELP.yield, {glossary: GLOSSARY})}
    <span id="yieldband"></span></li>`;
}
// The 0.5× / 2× range costs two extra solves: worked out only when the pilot asks for it.
function fillYieldBand(base = {}) {
  const el = document.getElementById('yieldband'); if (!el) return;
  el.innerHTML = '<button type="button" class="outline secondary inline-action" id="yieldband-show">Show the range at half and double the yield</button>';
  document.getElementById('yieldband-show').onclick = async () => {
    el.textContent = 'Working out the range…';
    const r = await AC.post(API + '/sensitivity', {base});
    if (!el.isConnected || r.superseded) return;
    const rows = (r.rows || []).filter(x => !x.error);
    el.textContent = rows.length ? 'At ' + rows.map(yieldBandPart).join(', at ') + '.'
      : 'The range is unavailable right now.';
  };
}
// One part of the range sentence. A re-plan that places nothing (colonies: 0) earns nothing because no colony
// pays for the time it takes at that yield, never a bare "0/day".
function yieldBandPart(x) {
  return x.colonies === 0 ? `${x.factor}× the yield no colony earns the time its trips take, so the plan places none`
    : `${x.factor}× the yield this plan makes ${isk(x.isk_per_day)}/day`;
}
document.addEventListener('click', async e => {
  const b = e.target.closest('button.send-route'); if (!b) return;
  const t = b.innerHTML; b.disabled = true;
  const r = await AC.post(API + '/waypoints', {character_id: +b.dataset.character, systems: JSON.parse(b.dataset.systems)});
  b.innerHTML = r.ok ? `Sent ${r.sent} waypoints to ${esc(r.character)}` : esc(r.error || 'Failed');
  setTimeout(() => { b.innerHTML = t; b.disabled = false; }, 4000);
});
// Folded character cards (guided result) print open, and fold back afterwards.
window.addEventListener('beforeprint', () => document.querySelectorAll('details.who-fold:not([open])').forEach(d => {
  d.open = true; d.dataset.printOpened = '1';
}));
window.addEventListener('afterprint', () => document.querySelectorAll('details.who-fold[data-print-opened]').forEach(d => {
  d.open = false; delete d.dataset.printOpened;
}));
// "Print build checklist" prints the plan shown last, as one compact table per character.
let PRINT_PLAN = null;
document.addEventListener('click', e => {
  if (!e.target.closest('button[data-print-checklist]') || !PRINT_PLAN) return;
  AC.printChecklist(PRINT_PLAN);
});
// Changes made on the result ("Never produce", "Scanned in game"): see richnessHTML / neverProduceHTML.
document.addEventListener('change', async e => {
  const box = e.target.closest('input[data-never]');
  if (box && typeof onNeverProduce === 'function') {
    NEVER = toggledNever(NEVER, box.dataset.never, box.checked);
    document.querySelectorAll('input[data-never]').forEach(b => { b.disabled = true; });
    onNeverProduce(NEVER);
    return;
  }
  const pick = e.target.closest('select[data-richness-planet]');
  if (!pick) return;
  const picks = document.querySelectorAll('select[data-richness-planet]');
  picks.forEach(p => { p.disabled = true; });
  const r = await AC.post(API + '/richness', {planet_id: +pick.dataset.richnessPlanet, richness: pick.value === '' ? null : +pick.value});
  if (r && r.ok) { if (typeof onRichnessSaved === 'function') onRichnessSaved(); return; }
  picks.forEach(p => { p.disabled = false; });
  pick.insertAdjacentHTML('afterend', `<span class="bad text-xs">${esc((r && r.error) || 'Could not save.')}</span>`);
});
// The compact richness button (richnessToggleHTML) turns into the scan picker when opened.
document.addEventListener('click', e => {
  const b = e.target.closest('button[data-richness-open]'); if (!b) return;
  b.insertAdjacentHTML('afterend', richnessHTML({planet_id: +b.dataset.richnessOpen, planet: b.dataset.planet,
    richness: +b.dataset.richness, richness_source: b.dataset.source}));
  const pick = b.nextElementSibling;
  b.remove();
  if (pick) pick.focus();
});
// A colony's value cell: its ISK/day, and which factories it supplies. A feeder whose own market value
// is 0 or meaningless says its value is counted at the factory, never a bare 0.
function colonyValueHTML(c, ids) {
  const feeds = (c.feeds || []).map(f =>
    `<br><span class="muted text-xs" title="${esc(num(f.units))} ${esc(f.item)}/day">→ feeds ${pilotHTML(f.character, ids, '’s')} ${esc(f.product)} factory</span>`).join('');
  return (c.value_at_factory && feeds ? `<span class="muted">value counted at the factory</span>` : isk(c.value_per_day)) + feeds;
}
// A character named in a line (feeds, transfers) with the portrait their card shows, so names that differ by
// one character (a zero for an O) are told apart at a glance. `ids`: name -> character id. The portrait, the name
// and `after` (a possessive "’s") stay on one line (.pilot in plan.css).
function pilotHTML(name, ids, after = '') {
  const id = ids && ids.get(name);
  return `<span class="pilot">${id ? `<img class="pilot-face" src="https://images.evetech.net/characters/${+id}/portrait?size=32" width="16" height="16" alt="" loading="lazy">` : ''}<span class="eve-name">${esc(name)}</span>${after}</span>`;
}
function pilotIds(res) {
  return new Map((res.characters || []).map(ch => [ch.name, ch.character_id]));
}
function colonyNotesHTML(c) {
  const notes = [...(c.upkeep && c.upkeep.issues || []), ...(c.notes || [])];
  if (!notes.length) return '';
  return `<details><summary class="warn">${AC.icon('triangle-alert')} Colony notes (${notes.length})</summary>` +
    `<ul class="wrap-text">${notes.map(n => `<li class="warn">${esc(n)}</li>`).join('')}</ul></details>`;
}
// Inputs the plan buys: what, where, how much per restock round and what it costs.
// How the bought inputs reach the drop-off, from their sources (#476): all by courier names where it delivers, all
// hauled yourself or all bought at home say so, and a mix says nothing here (each row's Where says it).
function inputsArrive(res) {
  const dropoff = (res.selling && res.selling.dropoff) || res.hub || '';
  const hubOf = ch => ({jita: 'Jita', amarr: 'Amarr'})[ch.split('_')[0]];
  const ways = new Set((res.bought || []).flatMap(r => (r.sources || []).filter(s => !(s.units_per_day <= 0)).map(s => {
    const ch = s.channel || '';
    return ch.startsWith('local') ? 'home' : ch.endsWith('_self') ? 'self' : hubOf(ch) === dropoff ? 'here' : 'courier';
  })));
  if (ways.size !== 1) return '';
  const way = [...ways][0];
  if (way === 'here') return `, bought in ${esc(dropoff)} where you are`;   // home in a trade hub (#512)
  if (way === 'courier') return `, priced with the courier to ${esc((res.selling && res.selling.origin) || res.hub)}`;
  return way === 'self' ? ', bought at the trade hub and hauled in yourself' : ', bought on the home market';
}
// Products you use yourself (#509): kept at home, counted in the plan at what buying them would cost you.
function keptHTML(res) {
  const rows = res.kept || [];
  if (!rows.length) return '';
  return `<h5>Kept for your industry <span class="muted">· ${isk(res.totals.kept_isk_per_day || 0)}/day</span></h5>
    <p class="muted text-small">You use these yourself, so they stay at your drop-off and aren't in any selling batch. The plan counts them at what buying them and bringing them there would cost you. Anything beyond the amount you use is sold as usual.</p>
    <div class="scroll"><table><thead><tr><th>Product</th><th>Per week</th><th>Would cost / unit</th><th>ISK / day</th></tr></thead><tbody>` +
    rows.map(r => `<tr><td>${AC.eveImg(r.item, 16)}${esc(r.item)} <span class="muted">P${r.tier}</span></td><td>${num(r.units_per_week)}</td>
      <td>${num(r.isk_per_unit, 2)}</td><td>${isk(r.isk_per_day)}</td></tr>`).join('') +
    `</tbody></table></div>`;
}
function boughtHTML(res) {
  const rows = res.bought || [];
  if (!rows.length) return '';
  const b = res.buying || {}, t = res.totals;
  const days = b.restock_days ? ` · ${num(b.restock_days, 1)} days per restock` : '';
  return `<h5>Inputs you buy <span class="muted">· ${isk(t.buy_isk_per_day)}/day${days}</span>${AC.helpFor(HELP.buy, {glossary: GLOSSARY})}</h5>
    <p class="muted text-small">Your factories run partly on inputs from the market${inputsArrive(res)}.
      About <b>${isk(t.capital_isk)}</b> stays tied up until the products are sold${b.budget_isk ? ` (your budget: ${isk(b.budget_isk)})` : b.enabled ? ' (your budget: no limit)' : ''};
      the plan buys at most ${Math.round((b.share || 0.1) * 100)}% of what a market trades a day. Operate lists what to buy for each restock.</p>
    <div class="scroll"><table><thead><tr><th>Input</th><th>Per day</th><th>Per restock</th><th>Where</th><th>ISK / unit</th><th>ISK / day</th></tr></thead><tbody>` +
    rows.map(r => `<tr><td>${AC.eveImg(r.item, 16)}${esc(r.item)} <span class="muted">P${r.tier}</span></td><td>${num(r.units_per_day)}</td>
      <td>${r.per_restock != null ? num(r.per_restock) : '–'}</td><td class="where">${esc(r.where || '–')}</td><td>${num(r.isk_per_unit, 2)}</td><td>${isk(r.isk_per_day)}</td></tr>`).join('') +
    `</tbody></table></div>`;
}
// Transfers between characters, one line per receiving character.
function transfersHTML(rows, ids) {
  if (!rows || !rows.length) return '';
  const by = new Map();
  for (const x of rows) { if (!by.has(x.to)) by.set(x.to, []); by.get(x.to).push(x); }
  return `<h5>Transfers between characters</h5><ul>` + [...by].map(([to, xs]) => `<li><b>${pilotHTML(to, ids)}</b> receives ` +
    xs.map(x => `<span>${AC.eveImg(x.item, 16)}${num(x.units_per_day)} ${esc(x.item)}/day from ${pilotHTML(x.from, ids)}</span>`).join(', ') +
    `</li>`).join('') + `</ul>`;
}
// Richness as scanned in game, per planet row: ESI can't show it, so it is an estimate from security (or
// measured from the pilot's own extractors) until the pilot says what the scan showed.
function richnessHTML(c, labels = RICHNESS) {
  if (!c.planet_id || !labels.length) return '';
  const src = c.richness_source || 'estimate', r = +c.richness;
  const base = src === 'scan' ? 'Back to the estimate' : richnessLabel(c, labels);
  let found = false;
  const opts = labels.map(([label, v]) => {
    const on = src === 'scan' && Math.abs(v - r) < 1e-6;
    found = found || on;
    return `<option value="${v}"${on ? ' selected' : ''}>Scanned: ${esc(label)} (${v}×)</option>`;
  }).join('');
  const own = src === 'scan' && !found ? `<option value="${r}" selected>Scanned: ${num(r, 2)}×</option>` : '';
  return `<select class="rich-pick" data-richness-planet="${+c.planet_id}" aria-label="Richness of ${esc(c.planet)} as scanned in game"
    title="Saved right away: it is what you saw in game, not a planner setting."><option value=""${src === 'scan' ? '' : ' selected'}>${esc(base)}</option><optgroup label="Scanned in game">${opts}${own}</optgroup></select>`;
}
// The same on the result as one short button ("Richness 1.22× (estimate)"): the picker with every scan label is
// built only when the pilot opens it, so a long plan doesn't repeat the full list on every planet row. What
// richness means is said once per table, by the "?" on its Planet column (HELP.richness).
function richnessLabel(c, labels = RICHNESS) {
  const src = c.richness_source || 'estimate', r = +c.richness;
  if (src === 'extractors') return `Richness ${num(r, 2)}× (your extractors)`;
  if (src === 'scan') {
    const hit = labels.find(([, v]) => Math.abs(v - r) < 1e-6);
    return hit ? `Richness ${hit[0]}, ${hit[1]}× (scanned)` : `Richness ${num(r, 2)}× (scanned)`;
  }
  return `Richness ${num(r, 2)}× (estimate)`;
}
// On the button the value and where it comes from are two unbreakable parts ("Richness 1.22×", "(estimate)"), so a
// narrow Planet cell wraps the label between them instead of the button running into the next column.
function richnessToggleHTML(c, labels = RICHNESS) {
  if (!c.planet_id || !labels.length) return '';
  const label = richnessLabel(c, labels), cut = label.lastIndexOf(' (') + 1 || label.length;
  return `<button type="button" class="rich-toggle outline secondary" data-richness-open="${+c.planet_id}"
    data-planet="${esc(c.planet)}" data-richness="${+c.richness}" data-source="${esc(c.richness_source || 'estimate')}"
    aria-label="${esc(c.planet)}: ${esc(label)}. Set what the in-game scan showed"><span>${esc(label.slice(0, cut).trim())}</span> <span>${esc(label.slice(cut))}</span></button>`;
}
// "Never produce": a checkbox per product this plan makes, plus the ones already left out (ticked).
function neverProduceHTML(res) {
  const never = res.never_produce || [];
  const made = new Map();
  for (const c of res.colonies || []) if (c.product && !made.has(c.product) && !never.includes(c.product)) made.set(c.product, +c.tier || 0);
  if (!made.size && !never.length) return '';
  const item = (n, on) => `<label><input type="checkbox" data-never="${esc(n)}"${on ? ' checked' : ''}> ${AC.eveImg(n, 16)}${esc(n)}</label>`;
  const names = [...made].sort((a, b) => a[1] - b[1] || a[0].localeCompare(b[0])).map(([n]) => n);
  return `<fieldset class="never-produce"><legend>Never produce</legend>
    <p class="muted compact-hint">Tick a product to plan without it${never.length ? '; untick one to allow it again' : ''}.</p>
    <div class="never-items">${names.map(n => item(n, false)).join('')}${never.map(n => item(n, true)).join('')}</div></fieldset>`;
}
// The names left out after ticking or unticking one product on the result.
function toggledNever(current, name, on) {
  const rest = (current || []).filter(n => n.toLowerCase() !== String(name).toLowerCase());
  return on ? [...rest, name] : rest;
}
// A batch valued at sell-order prices: what you list at, what that nets, what an instant sale would pay,
// and how much slower it is.
function sellOrdersHTML(b) {
  const so = b.sell_orders; if (!so) return '';
  const items = so.items.map(r => `${esc(r.item)}: list at ${num(r.list_price, 2)} → ${num(r.net, 2)} net` +
    (r.instant ? ` <span class="muted">(instant sale ${num(r.instant, 2)})</span>` : '')).join(' · ');
  const days = so.days ? `est. ${num(so.days[0], 1)}–${num(so.days[1], 1)} days to sell` : 'an unknown time to sell';
  return `<div class="muted text-small sell-orders"><b>Sell-order price</b> in ${esc(so.market)}: the lowest sell order there,
    after ${so.sales_tax_pct}% sales tax and ${so.broker_fee_pct}% broker fee. ${items}.<br>
    Slower than an instant sale: ${b.contract ? 'once the courier arrives (about 3 days), ' : ''}the orders take ${days};
    update them when you're undercut.</div>`;
}
// What the batches pay out per day (the Selling and Batches cards) next to the plan's ISK/day, and why they
// differ: res.income_check from service.income_check. Plans saved before it have none: no line.
function incomeCheckHTML(res) {
  const c = res.income_check; if (!c) return '';
  const small = x => Math.abs(x) < Math.max(5e5, 0.01 * Math.max(Math.abs(c.plan), Math.abs(c.paid)));
  const day = x => `${isk(x)} ISK/day`;
  const costs = [!small(c.customs) && `customs (${isk(c.customs)})`, !small(c.inputs) && `bought inputs (${isk(c.inputs)})`,
    !small(c.fuel || 0) && `isotopes for the trip that brings inputs (${isk(c.fuel)})`,
    !small(c.contracts_in || 0) && `courier contracts that bring inputs (${isk(c.contracts_in)})`].filter(Boolean);
  const parts = [];
  if (costs.length) parts.push(`that figure is after ${costs.join(' and ')}, which you pay apart from the batches`);
  if (!small(c.held)) parts.push(`${day(c.held)} sits in held-back batches and pays out with a later one`);
  if (c.kept && !small(c.kept)) parts.push(`${day(c.kept)} is what you use yourself, counted at what buying it would cost you, never paid out`);
  // Products no courier pays to ship (selling.sell_plan unpaid batches) are already left out of the plan figure.
  if (!small(c.unpaid || 0)) parts.push(`${day(c.unpaid)} of products no courier pays to ship isn't counted in either`);
  if (!small(c.other)) parts.push(`courier minimum fees, batch routing and rounding ${c.other > 0 ? '+' : '−'}${isk(Math.abs(c.other))}`);
  const same = !parts.length && small(c.paid - c.plan);
  return `<p class="muted text-small income-check">Paid out ≈ ${day(c.paid)} from the batches below, ${same ? 'about the same as' : 'against'} the ${day(c.plan)} above${parts.length ? ': ' + parts.join('; ') : ''}.</p>`;
}
// Say it once (#368): every caveat behind the numbers is listed once, in the Assumptions strip at the top of
// the result. The numbers it affects carry a short tag (estTag) that points there instead of repeating it.
// The home-sale wording comes from the server (selling.HOME_SALE_NOTE), so the exports say the same.
const HOME_SALE_CAVEAT = (typeof PLAN_DATA === 'object' && PLAN_DATA.home_sale_note) || '';
const SELF_HAUL_CAVEAT = 'Your own hauling trip is not priced: time, fuel and loss risk are yours.';
// With the trip estimate (planner/haul.py, #379): cargo per trip, loads, and the time it takes at your hour value.
// Plans since #427 carry the server's own words for which trip was priced and how (haul.priced_text).
function selfHaulCaveat(res) {
  const t = res.self_haul_trip;
  if (!t) return SELF_HAUL_CAVEAT;
  if (t.priced) return t.priced;    // names every hub with its own cargo and trips (#432)
  const hours = Math.round(t.minutes_per_week / 6) / 10;
  // Saved before: still one clause per hub, and two hubs are two trips, not two loads (#432).
  const hubs = (t.hubs || []).filter(h => h.out_m3 || h.in_m3);
  const one = h => h.jumps == null ? `${h.hub}: distance not known yet, so the trip time is an estimate` : `${h.hub}, ${h.jumps} jumps each way`;
  const far = hubs.length > 1 ? ` (${hubs.map(one).join('; ')})` : !t.hub ? '' : ` (${one(t)})`;
  const count = t.trips <= 1 ? '' : hubs.length > 1 ? ` (${t.trips} round trips: ${hubs.map(h => h.hub).join(' and ')})` : ` (${t.trips} freighter loads)`;
  return `Your own trip to the trade hub${far}: about ${m3(t.trip_m3)} per batch every ${num(t.every_days)} days` +
    `${count}, estimated at about ${hours} h a week of your time` +
    `${t.isk_per_day ? ` (${isk(t.isk_per_day * 7)} ISK a week at your goal's rate for trips)` : ''} and counted in the time estimate. ` +
    'The planner weighs that trip when it chooses the plan, but the ISK figures do not subtract it; fuel and loss risk are yours.';
}
// Plans saved before #368 stored the caveat at the start of each demand row's advice.
const LEGACY_CAVEAT = /^Unverified regional estimate:.*?are not priced\.\s*/;
function homeSaleUnverified(res) {
  return (res.selling?.batches || []).some(batch => batch.channel === 'local_buy');
}
function estTag(label, title) {
  return ` <a class="est-tag" href="#plan-assumptions" title="${esc(title)}">${esc(label)}</a>`;
}
function assumptionsHTML(res) {
  const items = [yieldHeadline(res)];
  if (homeSaleUnverified(res) && HOME_SALE_CAVEAT) items.push(`<li>${esc(HOME_SALE_CAVEAT)}</li>`);
  if (res.self_haul || res.self_haul_trip) items.push(`<li>${esc(selfHaulCaveat(res))}</li>`);
  const list = items.filter(Boolean);
  if (!list.length) return '';
  return `<section class="warnbox plan-assumptions" id="plan-assumptions" aria-labelledby="plan-assumptions-title">
    <h6 id="plan-assumptions-title">${AC.icon('info')} Assumptions behind these numbers</h6><ul>${list.join('')}</ul></section>`;
}
// One "restart every … · collect / restock every …" line in each card's header when every colony of the plan shares
// it, instead of one per row. Decided for the whole plan, so every character card has the same layout. Restarts
// work from anywhere (the upkeep "?" says so); collecting and restocking need a visit.
function sharedUpkeep(colonies) {
  const key = c => c.upkeep && (c.upkeep.visit_every_days || c.upkeep.restart_every_days) ? upkeepLine(c) : '';
  const first = colonies.length ? key(colonies[0]) : '';
  return first && colonies.every(c => key(c) === first) ? colonies[0] : null;
}
// Richness only changes what a planet's extractors pull: a factory row has no richness to set.
function extracts(c) {
  return !!(c.p0 && c.p0.length);
}
function upkeepLine(c) {
  const u = c.upkeep;
  if (u.restart_every_days === undefined)   // saved before restarts were told apart (#481): its own line
    return `${c.kind === 'miner' ? 'visit' : 'restock'} every ${num(u.visit_every_days, 1)} days · ${m3(u.capacity_m3)} buffer`;
  const visit = u.visit_every_days ? `${c.kind === 'miner' ? (u.why ? 'collect' : 'collect at least') : 'restock'} every ${num(u.visit_every_days, 1)} days${u.why ? ` (${esc(u.why)})` : ''}: ${m3(u.capacity_m3)} storage` : '';
  const restart = c.kind === 'miner' && u.restart_every_days ? `restart every ${num(u.restart_every_days, 1)} days` : '';
  return [restart, visit].filter(Boolean).join(' · ');
}
// Why a factory runs below full speed. A storage-bound one (#406) says so and that its plants
// finish each load early, so the plan's daily figure is an average, not the plants' speed.
function paceHTML(c) {
  if (!(c.utilisation < 0.99)) return '';
  const pace = c.upkeep && c.upkeep.pace;
  if (pace && pace.storage_bound) return `<br><span class="muted">${esc(pace.text)}</span>`;
  return `<br><span class="muted">runs at ${Math.round(c.utilisation * 100)}% (limited by ${esc(LIMITED_BY[c.limit] || 'inputs')})</span>`;
}

// opts.steps (guided setup): step id -> answer name, for "Change <answer>" links on warnings.
// opts.collapseCharacters (guided setup): each character's card is a disclosure, the first one open.
function planHTML(res, opts = {}) {
  if (res.error) return `<p class="bad">${esc(res.error)}</p>` + AC.planWarningsHTML(res.warnings, opts);
  PRINT_PLAN = res;
  NEVER = [...(res.never_produce || [])];
  const t = res.totals;
  // Headline income per week, the period of every other figure here (haul, restarts); the tables below go per day.
  const week = t.isk_per_week ?? (t.isk_per_day == null ? null : t.isk_per_day * 7);
  const tags = [homeSaleUnverified(res) && estTag('buyer unverified', 'Home-market sale: see Assumptions'),
    (planUsesExtraction(res) && res.yield && res.yield.head_yield && !res.yield.calibrated) && estTag('est. yield', 'Yield is an estimate: see Assumptions')].filter(Boolean).join('');
  let h = `<div class="cards plan-cards">
    <div class="card card-hero"><div class="v">${isk(week)}<small> ISK / week</small></div><div class="l">${res.self_haul ? (t.fuel_isk_per_day ? 'after taxes, fees &amp; isotopes, before your trip time' : 'after taxes &amp; fees, before your own trip') : 'after taxes, hauling &amp; fees'} · ${isk(t.isk_per_day)} / day${tags}${AC.helpFor(HELP.isk, {glossary: GLOSSARY})}</div></div>
    <div class="card"><div class="v">${m3(t.m3_per_week)}</div><div class="l">to haul / week</div></div>
    <div class="card"><div class="v">${t.colonies}/${t.slots_total}</div><div class="l">slots used</div></div>
    <div class="card"><div class="v">${count(t.restarts_per_week)}</div><div class="l">extractor restarts / week</div></div>
    <div class="card"><div class="v">${t.systems}</div><div class="l">system${t.systems === 1 ? '' : 's'} · drop-off ${esc(res.hub)}</div></div>
    ${t.factories ? `<div class="card"><div class="v">${t.factories}</div><div class="l">factory planets</div></div>` : ''}
    ${t.buy_isk_per_day ? `<div class="card"><div class="v">${isk(t.buy_isk_per_day * 7)}</div><div class="l">inputs bought / week (already subtracted)</div></div>
    <div class="card"><div class="v">${isk(t.capital_isk)}</div><div class="l">ISK tied up in inputs${AC.helpFor(HELP.buy, {glossary: GLOSSARY})}</div></div>` : ''}
  </div>`;
  const tier = AC.tierHelp(res.tier_need);
  const why = AC.tierReason ? AC.tierReason(res.tier_need) : '';   // #555
  if (why) h += `<p class="tier-reason">${esc(why)}</p>`;
  if (tier) h += `<p class="help-line">${AC.helpHTML({text: tier.text, label: tier.question, showLabel: true, more: GLOSSARY + '#higher-tiers'})}</p>`;
  if (res.home_anchor) {
    const home = res.home_anchor;
    h = `<p class="home-anchor">Based around <strong>${esc(home.system)}</strong> · within ${num(home.max_jumps)} gate jumps of home · ${home.max_systems ? `up to ${num(home.max_systems)} systems` : 'any number of systems'}. Home stays your collection and shipping point.</p>` + h;
  }
  const choice = res.area_choice;
  if (choice) h = `<p class="muted">Compared ${choice.compared} nearby area${choice.compared === 1 ? '' : 's'} and chose drop-off ${esc(choice.hub)}, about ${num(choice.minutes_per_week / 60, 1)} h/week of upkeep.</p>` + h;
  h = assumptionsHTML(res) + h;
  // The Assumptions strip already says the home-sale and own-trip caveats: the notes box doesn't repeat them.
  h += AC.planWarningsHTML((res.warnings || []).filter(w => !(w && ['home_sale_unverified', 'self_haul'].includes(w.code))), opts);
  h += `<div class="toolbar">
    <a href="${EXPORT}/templates.zip${EXPORT_Q}" data-export="templates.zip" role="button">${AC.icon('download')} Templates for this plan (${res.templates_needed.length})</a>${(res.templates_missing || []).length ? `<span class="warn">${res.templates_missing.length} not downloaded: the zip’s README links them on DalShooth’s GitHub</span>` : ''}
    <a href="${EXPORT}/plan.md${EXPORT_Q}" data-export="plan.md" role="button" class="outline">Export .md</a>
    <a href="${EXPORT}/plan.csv${EXPORT_Q}" data-export="plan.csv" role="button" class="outline">Export .csv</a>
    <button type="button" class="outline" data-print-checklist title="One table per character with tick boxes: planet, template and upkeep. Print it or save it as PDF.">${AC.icon('printer')} Print build checklist</button>
    ${res.colonies.some(c => c.action === 'new' || c.action === 'rebuild')
      ? `<a href="${EXPORT}/shopping.csv${EXPORT_Q}" data-export="shopping.csv" role="button" class="outline" title="Command centers and starter stock to buy, with where and for how much. The .md export has the full first-build checklist.">${AC.icon('package')} Shopping list .csv</a>` : ''}
  </div>`;
  const fold = !!opts.collapseCharacters;
  // A fresh plan is all new colonies: the badge only helps when new, kept and rebuilt ones mix.
  const mixed = new Set(res.colonies.map(c => c.action)).size > 1;
  // Plan-wide, so every character card has the same columns and upkeep lines, whatever its colonies are.
  const shared = sharedUpkeep(res.colonies);
  const needs = res.colonies.some(c => Object.keys(c.in_per_day || {}).length);
  const ids = pilotIds(res);
  res.characters.forEach((ch, index) => {
    const mine = res.colonies.filter(c => c.character_id === ch.character_id);
    const head = `<img src="https://images.evetech.net/characters/${ch.character_id}/portrait?size=64" alt="">
      <strong>${esc(ch.name)}</strong>
      <span class="muted">${ch.used}/${ch.slots} slots · ${isk(ch.value_per_day)}/day · ${m3(ch.m3_per_week)}/wk${shared ? ' · ' + upkeepLine(shared) : ''}</span>`;
    const route = `${ch.route ? `<span class="muted">${fold ? 'Route' : '· route'} ${ch.route.order.map(esc).join(' → ')} (${ch.route.round_trip_jumps} jumps)</span>` : ''}
      ${ch.route && (WAYPOINT_CHARS || []).some(w => w.character_id === ch.character_id)
        ? `<button class="outline send-route copy" data-character="${ch.character_id}" data-systems='${esc(JSON.stringify(ch.route.order))}'>${AC.icon('send')} Send route to EVE</button>` : ''}`;
    // Folded: the summary carries the name and figures; the route and its button sit inside (no buttons in a summary).
    h += fold
      ? `<details class="who who-fold"${index === 0 ? ' open' : ''}><summary class="h">${head}</summary>${route.trim() ? `<div class="h who-route">${route}</div>` : ''}`
      : `<div class="who"><div class="h">${head}${route}</div>`;
    const close = fold ? '</details>' : '</div>';
    if (!mine.length) { h += `<p class="muted">Nothing worth placing for this character with the current settings.</p>${close}`; return; }
    const upkeepHelp = AC.helpPartsFor(HELP.upkeep, {glossary: GLOSSARY});
    const rich = mine.some(extracts) ? AC.helpPartsFor(HELP.richness, {glossary: GLOSSARY}) : {button: '', answer: ''};
    h += `${rich.answer}${upkeepHelp.answer}<p class="muted text-xs template-credit">Templates by ${AC.externalLink(TEMPLATE_REPO, 'DalShooth')}: each name links to its template.</p>
      <div class="scroll"><table><thead><tr><th>Planet${rich.button}</th><th>Template to place${upkeepHelp.button}</th><th>Makes / day</th>${needs ? '<th>Needs / day</th>' : ''}<th>Value / day</th>${mixed ? '<th></th>' : ''}</tr></thead><tbody>`;
    for (const c of mine) {
      const outs = Object.entries(c.out_per_day).map(([k, v]) => `<span>${AC.eveImg(k)}${num(v)} ${esc(k)}</span>`).join(', ');
      const bought = c.bought_per_day || {};
      const ins = Object.entries(c.in_per_day).map(([k, v]) => `<span>${AC.eveImg(k, 16)}${num(v)} ${esc(k)}${bought[k]
        ? ` <span class="muted">(${bought[k] >= v - 0.5 ? 'bought' : num(bought[k]) + ' bought'})</span>` : ''}</span>`).join('<br>');
      h += `<tr>
        <td><div class="cellimg">${AC.planetImg(c.planet_type, 28)}<div>${esc(c.planet)}<br><span class="muted">${esc(c.planet_type)} · sec ${c.security}</span>${extracts(c) ? richnessToggleHTML(c) : ''}</div></div></td>
        <td><div class="cellimg">${AC.structureImg(c.kind === 'miner' ? 'miner' : (c.tier === 4 ? 'factory_p4' : 'factory'), 24)}<div>${AC.externalLink(c.template_url, c.template, {cls: `kind-${c.kind}`})}
            ${c.p0.length ? `<br><span class="muted">extract ${c.p0.map(esc).join(', ')}</span>` : ''}
            ${paceHTML(c)}
            ${!shared && c.upkeep && (c.upkeep.visit_every_days || c.upkeep.restart_every_days) ? `<br><span class="muted">${upkeepLine(c)}</span>` : ''}
            ${colonyNotesHTML(c)}</div></div></td>
        <td><span class="itemlist">${outs}</span> <span class="muted">P${c.tier}</span></td>
        ${needs ? `<td class="muted">${ins || '-'}</td>` : ''}
        <td>${colonyValueHTML(c, ids)}</td>
        ${mixed ? `<td><span class="act ${c.action}">${c.action}</span></td>` : ''}</tr>`;
    }
    h += `</tbody></table></div>${close}`;
  });
  h += neverProduceHTML(res);
  h += keptHTML(res);
  h += boughtHTML(res);
  h += transfersHTML(res.transfers, ids);
  if (res.removals.length) {
    h += `<h5>Current colonies to pick up &amp; remove</h5><ul>` + res.removals.map(x =>
      `<li>${esc(x.character)}: ${esc(x.current)} (${x.planet ? esc(x.planet) : 'planet ' + esc(x.planet_id)})</li>`).join('') + `</ul>`;
  }
  h += renderSelling(res);
  h += `<p class="muted">Solved in ${res.solve_seconds}s over ${res.systems_in_scope} systems in reach.</p>`;
  return h;
}

function renderSelling(res) {
  const sp = res.selling; if (!sp) return '';
  const L = res.channel_labels || {};
  let h = `<h5 class="selling-heading">How you get paid <span class="muted">· every ${sp.every_days} days from ${esc(sp.dropoff)} · ≈ ${isk(sp.net_per_cycle)} per batch</span>${AC.helpFor(HELP.courier, {glossary: GLOSSARY})}</h5>`;
  h += incomeCheckHTML(res);
  // #475: the round trips to the courier pickup (haul.stage), said once for every batch and the inputs back.
  const st = res.stage_trip;
  if (st && st.text) h += `<p class="muted text-small stage-trip">Take the goods to ${esc(st.pickup)} and collect bought inputs there: ${esc(st.text)} (about ${m3(st.out_m3)} out and ${m3(st.in_m3)} back every ${num(st.every_days)} days), counted in your time.</p>`;
  const tx = res.taxes || {};
  h += `<p class="muted text-small">` + (res.seller
    ? `Sell with <b>${esc(res.seller.name)}</b>: Accounting ${res.seller.accounting} → ${tx.sales_tax_pct}% sales tax, Broker Relations ${res.seller.broker_relations} → ${tx.broker_fee_pct}% broker fee.
       Other characters hand their products to ${esc(res.seller.name)} at the drop-off with a 0 ISK item exchange contract.`
    : `Sales tax ${tx.sales_tax_pct}%, broker fee ${tx.broker_fee_pct}% (set in <a href="${SETTINGS_URL}">Settings</a>).`) + `</p>`;
  for (const b of sp.batches) {
    const items = Object.entries(b.items).map(([k, v]) => `<span>${AC.eveImg(k, 16)}${num(v)} ${esc(k)}</span>`).join(' ');
    const regional = b.channel === 'local_buy';
    const label = regional ? 'Home-market estimate (buyer unverified)' : b.label;
    const speed = regional ? 'verify buyer first' : b.speed;
    h += `<div class="who ${b.hold ? 'held-batch' : ''}"><div class="h"><strong>${esc(label)}</strong>
      <span class="muted">${esc(speed)} · ${m3(b.m3)} · ${b.unpaid ? 'no courier pays' : b.hold ? 'hold' : '≈ ' + isk(b.net) + ' net'}${!b.hold && b.quoted_net !== undefined ? ` (${isk(b.quoted_net)} at quoted prices)` : ''}</span>${regional ? estTag('buyer unverified', 'Home-market sale: see Assumptions') : ''}</div>
      <div class="muted itemlist">${items}</div>`;
    if (!regional && b.note) h += `<div class="warnbox">${esc(b.note)}</div>`;
    h += sellOrdersHTML(b);
    if (b.contract && b.contract.type === 'Courier' && !b.unpaid)   // #473: no courier pays: no contract to make
      h += `<div class="muted contract-note">Contract: Courier${b.contract.courier && b.contract.courier !== b.contract.assign_to ? ` (${esc(b.contract.courier)})` : ''} · Private to <b>${esc(b.contract.assign_to)}</b> · ${esc(b.contract.from)} → ${esc(b.contract.to)} ·
            ${b.contract.contracts_needed > 1 && b.contract.each
              ? `${b.contract.contracts_needed} contracts, each ${m3(b.contract.each.volume)} with reward <b>${num(b.contract.each.reward)}</b> and collateral <b>${num(b.contract.each.collateral)}</b> (${num(b.contract.reward)} reward in all)`
              : `reward <b>${num(b.contract.reward)}</b> · collateral <b>${num(b.contract.collateral)}</b>`} · expires in ${b.contract.expiration}, ${b.contract.completion} to complete</div>`
          + (b.contract.move_first ? `<div class="warnbox">${esc(b.contract.move_first)}</div>` : '');
    if (b.contract && b.contract.type === 'Item Exchange')
      h += `<div class="muted contract-note">${esc(b.contract.how)}${b.contract.site
        ? ` ${AC.externalLink(b.contract.site, `Open ${b.buyback?.name || 'the buyback'}`)}` : ''}</div>`;
    h += `</div>`;
  }
  if (sp.unsellable && sp.unsellable.length) h += `<div class="warnbox">No enabled way to sell: ${sp.unsellable.map(esc).join(', ')}</div>`;
  h += renderDemand(res.demand);
  h += `<details><summary class="muted">Per-product comparison (net ISK per unit)</summary><div class="scroll"><table><thead><tr><th>Product</th><th>Jita buy</th>` +
       Object.keys(L).map(k => `<th>${esc(L[k])}</th>`).join('') + `</tr></thead><tbody>` +
       res.channels.map(r => `<tr><td>${AC.eveImg(r.item, 16)}${esc(r.item)} <span class="muted">P${r.tier}</span></td><td>${num(r.jita_buy)}</td>` +
         Object.keys(L).map(k => `<td ${r.best === k ? 'class="ok"' : ''}>${r.channels[k] !== undefined ? num(r.channels[k]) : '<span class="muted">–</span>'}</td>`).join('') + `</tr>`).join('') +
       `</tbody></table></div></details>`;
  return h;
}

// Can the output actually be sold there? Visible buyers, recent trades and real proceeds per product.
const DEMAND_STATUS = {ok: ['ok', 'Enough buyers'], thin: ['warn', 'Thin market'], short: ['bad', 'Not enough buyers'],
                       slow: ['warn', 'Slow to sell'], unknown: ['muted', 'Little evidence']};
// Small figures for the demand table (#369): a share bar, a day-count strip and price levels walked.
// Drawn as SVG: sizes are attributes, because the page's CSP blocks inline style attributes.
function meterHTML(fraction, tone, title) {
  const w = Math.max(2, Math.min(100, fraction * 100));
  return `<svg class="meter ${tone}" viewBox="0 0 100 6" preserveAspectRatio="none" role="img" aria-label="${esc(title)}"><title>${esc(title)}</title>` +
    `<rect class="track" width="100" height="6"/><rect class="fill" width="${w.toFixed(1)}" height="6"/></svg>`;
}
function segmentsHTML(days, window, n = 10) {
  const on = window ? Math.round(days / window * n) : 0;
  return `<span class="segments" aria-hidden="true">${Array.from({length: n}, (_, i) => `<i${i < on ? ' class="on"' : ''}></i>`).join('')}</span>`;
}
function levelsHTML(levels) {
  if (!(levels > 1)) return '';
  const k = Math.min(levels, 5);
  const bars = Array.from({length: k}, (_, i) => { const h = 12 - i * (7 / k); return `<rect x="${i * 4}" y="${(12 - h).toFixed(1)}" width="3" height="${h.toFixed(1)}"/>`; }).join('');
  return ` <svg class="levels" viewBox="0 0 ${k * 4 - 1} 12" width="${k * 4 - 1}" height="12" role="img" aria-label="${levels} price levels">` +
    `<title>Selling the whole batch walks ${levels} price levels down the order book</title>${bars}</svg>`;
}
function renderDemand(d) {
  if (!d || !d.rows || !d.rows.length) return '';
  const lo = Math.round(d.capture[0] * 100), hi = Math.round(d.capture[1] * 100);
  let h = `<h5 class="demand-heading">Market demand <span class="muted">· can each batch actually be sold there?</span></h5>
    <p class="muted text-small">Order books refreshed ${esc(AC.ago(d.books_at))} ·
    trade history ${d.history_at ? esc(AC.ago(d.history_at)) + (d.history_window ? ` (last ${d.history_window} days)` : '') : 'not loaded yet: it refreshes in the background, check back shortly'}.
    Buy-order estimates walk the visible buy orders after sales tax and the same hauling cost as above.
    Sell-order times are <b>estimates</b>, assuming you capture ${lo}–${hi}% of the units the region trades per day.</p>`;
  const adjusted = d.replanned || [], dropped = d.dropped || [];
  if (adjusted.length || dropped.length) {
    const n = adjusted.length + dropped.length;
    h += `<details class="text-small"><summary class="muted">We adjusted ${n} product${n === 1 ? '' : 's'} to what the market can really take. Details</summary><ul>` +
         adjusted.map(r => `<li>${esc(r.item)}: counted at ${num(r.realistic, 0)} instead of ${num(r.quoted, 0)} ISK per unit${r.reason ? ` (${esc(r.reason)})` : ''}.</li>`).join('') +
         dropped.map(r => `<li>Dropped ${esc(r.item)}${r.reason ? `: ${esc(r.reason)}` : ''}.</li>`).join('') +
         `</ul><p class="muted">"Counted at" is what one batch really earns per shipping cycle: what the visible buyers pay, or the share of slow sell orders that sells in time. The batch totals above use these values.</p></details>`;
  }
  h += `<div class="scroll"><table class="demand demand-charts"><thead><tr><th>Product</th><th>Per batch</th>
    <th>Your share of daily trade</th><th>Trading days</th><th>Selling the batch</th><th>Status</th></tr></thead><tbody>`;
  for (const r of d.rows) {
    const regional = r.location_unverified || r.channel === 'local_buy' || r.market === 'home';
    const [cls, label] = regional ? ['warn', 'Buyer location unverified'] : r.book_missing ? ['muted', 'Not checked'] : DEMAND_STATUS[r.status] || DEMAND_STATUS.unknown;
    const advice = String(r.advice || '').replace(LEGACY_CAVEAT, '');
    const hs = r.history;
    // Share of what the market trades a day: a bar, so "buyers may not refill" is visible at a glance.
    const share = Number.isFinite(r.volume_share) ? r.volume_share : null;
    const shareCell = hs && hs.days
      ? `${share != null ? meterHTML(share, share > 0.5 ? 'bad' : share > 0.25 ? 'warn' : 'ok',
          `Plan output ${num(r.per_day)}/day against ${num(hs.avg_volume)} traded/day`) : ''}
        <span class="muted text-xs">${num(r.per_day)} of ${num(hs.avg_volume)} / day${share != null ? ` · plan = ${AC.pct(share * 100, 0)}` : ''}</span>`
      : '<span class="muted">no history</span>';
    // How many days of the window had any trade: a row of segments, filled in proportion (not which days).
    const daysCell = hs && hs.days
      ? `${segmentsHTML(hs.days, hs.window)}<span class="muted text-xs">${hs.days}/${hs.window} days with trades</span>`
      : '<span class="muted">–</span>';
    let sale = '<span class="muted">Buyback</span>';
    if (r.book_missing) {
      sale = '<span class="muted">order book not loaded</span>';
    } else if (r.min_volume_only) {
      sale = '<span class="bad">only minimum-volume buy orders</span>';
    } else if (r.immediate) {
      const im = r.immediate;
      sale = !im.filled ? '<span class="bad">no visible buyers</span>'
        : `≈ ${num(im.avg_net, 2)} net / unit${levelsHTML(im.levels)}<br><span class="muted text-xs">${im.short ? `fills ${num(im.filled)} of ${num(r.qty)}` : 'fills all'}` +
          `${im.avg_net < im.quoted_net ? ` · quoted ${num(im.quoted_net, 2)}` : ''}${r.side !== 'sell' && !r.book_missing ? ` · ${num(r.visible_units)} visible` : ''}</span>`;
    } else if (r.side === 'sell') {
      sale = r.horizon_days ? `est. ${num(r.horizon_days[0], 1)}–${num(r.horizon_days[1], 1)} days` : '<span class="muted">no estimate</span>';
      if (Number.isFinite(r.price_uncertainty_pct)) sale += `<br><span class="muted text-xs">price moved ±${AC.pct(r.price_uncertainty_pct)}</span>`;
    }
    const status = regional ? estTag(label, 'Home-market sale: see Assumptions') : `<span class="status-pill ${cls}">${esc(label)}</span>`;
    h += `<tr><td>${AC.eveImg(r.item, 16)}${esc(r.item)} <span class="muted">P${r.tier}</span>
        <br><span class="muted text-xs">${esc(regional ? String(r.market_label || '').replace(/\s*\(.*\)$/, '') : r.market_label)}${r.unpaid ? ' · no courier pays, not counted as income' : r.hold ? ' · held for a later batch' : ''}</span></td>
      <td>${num(r.qty)}</td><td class="demand-viz">${shareCell}</td><td class="demand-viz">${daysCell}</td><td>${sale}</td>
      <td>${status}${advice ? `<details class="demand-why"><summary class="muted text-xs">Why</summary><p class="muted text-xs">${esc(advice)}</p></details>` : ''}</td></tr>`;
  }
  return h + `</tbody></table></div>`;
}
