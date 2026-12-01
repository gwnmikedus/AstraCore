// The guided plan wizard (pi/guide.html): one question at a time, then the plan.
// Server data: the page's <script type="application/json" id="plan-data"> block (read by js/plan-render.js,
// which is loaded first and also provides planHTML, fillYieldBand, HELP and GLOSSARY).
const S = JSON.parse(PLAN_DATA.settings_json);
const SELLER = PLAN_DATA.seller || {};
const PLANS = PLAN_DATA.plans || [];
const WAYPOINT_CHARS = PLAN_DATA.waypoints || [];
const FIRST_VISIT = !!PLAN_DATA.first_visit;
const BLOCKED = +PLAN_DATA.blocked_characters || 0;   // included characters no template fits yet (CCU too low)
const PLANNABLE = +PLAN_DATA.eligible_characters || 0;   // characters the planner can place colonies for
const HOME_MARKET = PLAN_DATA.home_market || '';
const EXPERT_URL = PLAN_DATA.expert_url, ADVANCED_URL = PLAN_DATA.advanced_url, OPERATE_URL = PLAN_DATA.operate_url;
const $ = id => document.getElementById(id);
const {isk, iskRound, num, m3, count, duration, esc} = AC;
const FLOW = AC.guideFlow;   // js/guide-flow.js: Continue and tracker reasons, plan stages, step direction
const API = PLAN_DATA.api, SETTINGS_URL = PLAN_DATA.settings_url;
let EXPORT = PLAN_DATA.export, EXPORT_Q = '?current=1';

// ---- the questions --------------------------------------------------------------------------
// In the order a pilot decides (#425): their routine (goal, logins), where they live and how they sell from there,
// then where the colonies go and what they make. Each step values its answers with the steps before it, so Selling
// comes before the steps whose cards depend on a selling route.
// Options are listed from least to most effort; the suggestion is the cheapest answer that earns
// close enough to the best, where "close enough" comes from what extra work has to earn for your goal (#464).
let SELL_COVERAGE = PLAN_DATA.selling_coverage || {};
const SELL = {
  nohaul: {use_self_haul: false, use_buyback: false, use_local: true, use_jita: false, use_amarr: false, use_sell_orders: false},
  buyback: {use_self_haul: false, use_buyback: true, use_local: false, use_jita: false, use_amarr: false, use_sell_orders: false},
  courier: {use_self_haul: false, use_buyback: false, use_local: false, use_jita: true, use_amarr: true, use_sell_orders: false},
  self: {use_self_haul: true, use_buyback: false, use_local: false, use_jita: true, use_amarr: true, use_sell_orders: false},
  orders: {use_self_haul: false, use_buyback: false, use_local: false, use_jita: true, use_amarr: true, use_sell_orders: true},
};
// settings.auto_teamwork: once factories are allowed (Up to P2 and up) characters supply each other until the pilot
// chooses Teamwork (#553: from P3 only, Up to P2 planned without it and showed less than a P2-only Up to P4 plan).
const autoTeamwork = st => !st.cross_character && !st.cross_character_set && +st.max_tier >= 2 && PLANNABLE > 1;
const STEPS = [
  // #497: PI takes two kinds of time. Restarts and logins fit in any login, from anywhere, and are never weighed;
  // trips (stops, customs-office pickups, hauling, restocks) are, at what the goal asks per hour of them.
  {id: 'goal', title: 'Goal', q: 'How many trips will you fly for PI?', isGoal: true,
   intro: 'PI takes two kinds of time. Restarting extractors works from anywhere, in logins you make anyway. Trips are what you fly only for PI: to the systems of your colonies, pulling goods out of customs offices, hauling and restocking factories. ' +
          'Your goal sets what an extra trip has to earn before the planner takes it on. The plan then shows its trips and what they earn an hour, so you can hold them against what you make elsewhere.',
   options: [
     // the rates come from settings.HOUR_DEFAULTS, read when the card is drawn
     {id: 'passive', icon: 'moon', label: 'Set and forget', patch: {effort: 0}, get blurb() { return `Fewest trips: an extra system, load or restock only when it earns about ${iskRound(HOUR_DEFAULT.passive)} ISK an hour of flying.`; }},
     {id: 'balanced', icon: 'scale', label: 'Balanced', patch: {effort: 50}, get blurb() { return `An extra trip when it earns about ${iskRound(HOUR_DEFAULT.balanced)} ISK an hour of flying.`; }},
     {id: 'max', icon: 'coins', label: 'Maximum ISK', patch: {effort: 100}, blurb: 'Every trip that adds ISK, within your travel range: more systems and more hauling.'}],
   match: st => st.effort <= 25 ? 'passive' : st.effort <= 75 ? 'balanced' : 'max'},
  {id: 'cycle', title: 'Logins', q: 'How often can you log in to restart extractors?',
   intro: 'Extractors slow down the longer a program runs (EVE’s official extraction formula): a 1-day program gives about 1.5× the hourly output of a 3-day one, a weekly one about 0.6×. Each restart is a quick login, but on every miner planet.',
   options: [
     {id: 1, icon: 'calendar', label: 'Every day', patch: {cycle_days: 1}, blurb: 'Most ISK per extractor, but it becomes a daily chore.'},
     {id: 2, icon: 'calendar', label: 'Every 2 days', patch: {cycle_days: 2}, blurb: ''},
     {id: 3, icon: 'calendar', label: 'Every 3 days', patch: {cycle_days: 3}, blurb: 'The usual compromise.'},
     {id: 7, icon: 'calendar-days', label: 'Once a week', patch: {cycle_days: 7}, blurb: 'One login a week, but much less output.'}],
   match: st => +st.cycle_days, logins: true,
   custom: st => ({id: +st.cycle_days, icon: 'map-pin', label: `Every ${st.cycle_days} days`, patch: {cycle_days: +st.cycle_days}, blurb: 'Your current setting.'})},
  {id: 'home', title: 'Home', q: 'Where are you based?', options: [], match: st => st.home_system || null,
   custom: st => ({label: st.home_system || 'Choose a home system'})},
  {id: 'sell', title: 'Selling', extras: ['batch', 'ship', 'anyway'], q: 'How do you want to turn products into ISK?',
   intro: '',
   options: [
     {id: 'nohaul', icon: 'house', label: 'Home-market estimate', patch: SELL.nohaul, blurb: 'Regional buy prices in ' + HOME_MARKET + '. Confirm the buyer’s location, order range and access; delivery costs are not priced.'},
     {id: 'buyback', icon: 'handshake', label: 'Sell to your buyback', patch: SELL.buyback, blurb: 'Your alliance or corp buyback only. Confirm eligibility, accepted products and current terms with it.'},
     {id: 'courier', icon: 'truck', label: 'Courier to Jita / Amarr', patch: SELL.courier, blurb: 'A courier hauls it, you sell into buy orders on arrival.'},
     {id: 'self', icon: 'truck', label: 'Haul to Jita / Amarr myself', patch: SELL.self, blurb: 'Sell to visible buy orders. The trip is estimated for your ship (under Fine-tune); loss risk is not priced.'},
     {id: 'orders', icon: 'trending-up', label: 'Courier and list sell orders', patch: SELL.orders, blurb: 'Better prices, but you list orders and update them when undercut.'}],
   match: st => {
     const k = Object.keys(SELL).find(k => Object.entries(SELL[k]).every(([f, v]) => !!st[f] === v)) || null;
     const own = k === 'self' ? 'self_own' : k === 'courier' || k === 'orders' ? 'courier_own' : null;
     return own && sellBuyPatch() && !st.buy_inputs ? own : k;
   }},
  {id: 'area', title: 'Travel range', extras: ['share', 'fleet', 'roam'], q: 'How far from home will you travel for colonies?', isArea: true,
   get intro() { return 'More systems mean more planets to choose from (better types, richer deposits), but every system is a stop on your pickup round. ' +
          `Another distance or number of systems? Set <i>Max jumps</i> and <i>Max systems</i> on the <a href="${ADVANCED_URL}">Advanced page</a>: your setting then shows here as its own answer.`; },
   options: [
     {id: 'compact', icon: 'map-pin', label: 'One system', patch: {max_systems: 1, max_jumps: 0}, blurb: 'All colonies in your home system.'},
     {id: 'near', icon: 'route', label: 'Within 3 jumps of home', patch: {max_systems: 3, max_jumps: 3}, blurb: 'Up to 3 systems, none more than 3 jumps from home.'},
     {id: 'wide', icon: 'map', label: 'Within 6 jumps of home', patch: {max_systems: 0, max_jumps: 6}, blurb: 'Any number of systems, all within 6 jumps of home.'}],
   match: st => (+st.max_systems === 1 && +st.max_jumps === 0) ? 'compact' : (+st.max_systems === 3 && +st.max_jumps === 3) ? 'near'
               : (+st.max_systems === 0 && +st.max_jumps === 6) ? 'wide' : 'custom',
   custom: st => ({id: 'custom', icon: 'map-pin', label: `${+st.max_systems ? `Up to ${+st.max_systems} system${+st.max_systems === 1 ? '' : 's'}` : 'Any number of systems'}, ≤ ${st.max_jumps} jumps`,
                   patch: {max_systems: +st.max_systems, max_jumps: +st.max_jumps}, blurb: 'Your current setting.'})},
  {id: 'tier', title: 'Products', q: 'How far should your planets process?',
   intro: 'Miner planets turn raw resources (P0) into P1 on their own. Factory planets turn P1 into P2 and up: worth more per m³, so less hauling. But a factory has to be stocked with its inputs on every run.',
   options: [
     {id: 1, icon: 'pickaxe', label: 'Only P1 (miners)', patch: {max_tier: 1}, blurb: 'Every planet works alone: restart, pick up, sell. P1 sells through trade-hub or local buy orders.'},
     {id: 2, icon: 'factory', label: 'Up to P2', patch: {max_tier: 2}, blurb: 'Adds factories that combine two P1 into P2, where that pays.'},
     {id: 3, icon: 'factory', label: 'Up to P3', patch: {max_tier: 3}, blurb: 'Longer chains: more inputs to move between planets.'},
     {id: 4, icon: 'rocket', label: 'Up to P4', patch: {max_tier: 4}, blurb: 'Allows any factory. The planner only uses one if the ISK justifies it.'}],
   match: st => +st.max_tier},
  {id: 'buy', title: 'Buying', extras: ['chain'], q: 'May your factories run on inputs you buy?', metric: 'buy',
   // The home market (settings: the site's home regions) is named only where the drop-off is in it (SELL_COVERAGE.local).
   get intro() { return `Most pilots who make P3 or P4 don’t mine every input: they buy P1, P2 or P3 in ${SELL_COVERAGE.local && HOME_MARKET ? `Jita, Amarr or at home (${esc(HOME_MARKET)})` : 'Jita or Amarr'} and run a few factory planets on it. ` +
          `The planner counts the price, ${SELL_COVERAGE.trade_hub && !SELL_COVERAGE.courier ? 'any trip' : 'the courier'} to your drop-off and customs, never buys more than 10% of what a market trades a day, and keeps the ISK tied up in inputs within your budget. ` +
          'Bought inputs are paid back when you sell, so they cost ISK up front, not per day.'; },
   options: [
     {id: 'own', icon: 'pickaxe', label: 'Only my own production', patch: {buy_inputs: false, input_budget_isk: 0}, blurb: 'Factories run only on what your miners make. No ISK tied up.'},
     {id: 'b1', icon: 'wallet', label: 'Buy, up to 1B ISK tied up', patch: {buy_inputs: true, input_budget_isk: 1e9}, blurb: 'A small stake: enough for a factory planet or two.'},
     {id: 'b5', icon: 'wallet', label: 'Buy, up to 5B ISK tied up', patch: {buy_inputs: true, input_budget_isk: 5e9}, blurb: 'Room for several factory planets on bought inputs.'},
     {id: 'free', icon: 'coins', label: 'Buy whatever pays', patch: {buy_inputs: true, input_budget_isk: 0}, blurb: 'No budget limit: the market’s volume is the only cap.'}],
   match: st => !st.buy_inputs ? 'own' : +st.input_budget_isk === 1e9 ? 'b1' : +st.input_budget_isk === 5e9 ? 'b5' : +st.input_budget_isk === 0 ? 'free' : 'custom',
   custom: st => ({id: 'custom', icon: 'wallet', label: `Buy, up to ${isk(+st.input_budget_isk)} ISK tied up`, patch: {buy_inputs: true, input_budget_isk: +st.input_budget_isk}, blurb: 'Your current setting.'})},
  {id: 'plan', title: 'Your plan'},
];
// Fine-tune settings (#425): each belongs to one step and is set on that step's screen, under Fine-tune, so it never
// needs a step of its own. Same shape as a step's question (labelOf, answerOf and stepHelp work on them).
const EXTRAS = Object.fromEntries([
  {id: 'share', title: 'Planets', q: 'May several of your characters mine the same planet?',
   intro: 'This is about miners. Each character can have one colony per planet, and factories always share planets as far as that allows: they use no deposits. Putting 2–3 of your characters’ miners on one good planet means fewer systems to visit, but miners on the same resource share its deposits (each extra one counts at a lower yield).',
   options: [
     {id: 1, icon: 'user', label: 'One of mine per planet', patch: {per_planet: 1}, blurb: 'One miner per planet: full yield everywhere, spread over more planets.'},
     {id: 2, icon: 'users', label: 'Up to 2', patch: {per_planet: 2}, blurb: 'Good planets get mined twice.'},
     {id: 3, icon: 'users', label: 'Up to 3', patch: {per_planet: 3}, blurb: 'Tightest grouping of miners, lowest extra yield.'}],
   match: st => +st.per_planet},
  // #499: characters on one account fly one at a time; multiboxed accounts fly one round together.
  {id: 'fleet', title: 'Flying', q: 'Do your characters fly their PI rounds together?', when: () => PLANNABLE > 1,
   intro: 'Characters on one account can’t be online at the same time, so each flies its own round from the drop-off. If they’re on separate accounts and you multibox them, they fly one round together: a system they share is one stop, and the gates on the way count once.',
   options: [
     {id: false, icon: 'user', label: 'One at a time', patch: {fly_together: false}, blurb: 'Each character flies its own round: the usual setup with several characters on one account.'},
     {id: true, icon: 'users', label: 'Together (multiboxing)', patch: {fly_together: true}, blurb: 'Your characters fly as one fleet, so shared systems and gates count once in your trips.'}],
   match: st => !!st.fly_together},
  // A pilot who rats, roams or patrols the travel range stops at a colony on the way: only its pickup is PI time.
  {id: 'roam', title: 'On your way', q: 'Are you out in this range anyway?',
   intro: 'If you rat, roam or patrol the systems in your travel range, stopping at a colony is a short detour, not a trip of its own: the flying needn’t count against PI. Pulling goods out of customs offices, restocking factories and hauling still count.',
   options: [
     {id: false, icon: 'route', label: 'No, PI rounds are trips of their own', patch: {rounds_anyway: false}, blurb: 'Every stop and gate on your rounds counts in your trips.'},
     {id: true, icon: 'orbit', label: 'Yes, I’m out there anyway', patch: {rounds_anyway: true}, blurb: 'Stops and gates don’t count; customs-office pickups, restocks and hauling still do.'}],
   match: st => !!st.rounds_anyway},
  {id: 'chain', title: 'Teamwork', q: 'May your characters supply each other?',
   intro: 'A factory needs inputs from several miners. Without this, each factory is fed only by miners of the same character. With it, one character’s P1 can go to another character’s factory: you move it with 0 ISK contracts between your own characters.',
   options: [
     {id: false, icon: 'user', label: 'No, each character on its own', patch: {cross_character: false, cross_character_set: true}, blurb: 'No contracts between your characters. Each factory must then be fed by its own character, or run on bought inputs.'},
     {id: true, icon: 'handshake', label: 'Yes, they can trade', patch: {cross_character: true, cross_character_set: true}, blurb: 'More factories fit, but there are contracts to create on every haul.'}],
   match: st => !!st.cross_character || autoTeamwork(st)},
  {id: 'batch', title: 'Batches', q: 'How often do you want to sell a batch?',
   intro: 'Couriers charge a minimum fee per contract. Bigger, less frequent batches spread that fee; smaller ones turn into ISK sooner.',
   options: [
     {id: 7, icon: 'package', label: 'Every week', patch: {ship_every_days: 7}, blurb: 'ISK comes in quickly; more frequent trips with smaller batches.'},
     {id: 14, icon: 'package', label: 'Every 2 weeks', patch: {ship_every_days: 14}, blurb: ''},
     {id: 28, icon: 'boxes', label: 'Every 4 weeks', patch: {ship_every_days: 28}, blurb: 'One big haul a month: fewer trips with more cargo.'}],
   match: st => +st.ship_every_days,
   custom: st => ({id: +st.ship_every_days, icon: 'map-pin', label: `Every ${st.ship_every_days} days`, patch: {ship_every_days: +st.ship_every_days}, blurb: 'Your current setting.'})},
  // Your own trip (#427): shown once you haul it yourself; that answer's card is planned with them.
  {id: 'ship', title: 'Ship', q: 'What ship do you haul it in?', when: st => !!st.use_self_haul,
   intro: 'A freighter takes every gate to the hub. A jump freighter jumps from cyno to cyno to low-sec near the hub, then takes the last gates: far quicker from null-sec, but it burns isotopes, which the planner charges at the Jita price. Each hull burns its own isotope.',
   options: [
     {id: 'gate', icon: 'truck', label: 'Freighter, through gates', patch: {self_haul_ship: 'gate'}, blurb: 'High-sec only: about 350,000 m³ per load, every gate counts in your time. From low- or null-sec the planner prices a jump freighter instead.'},
     ...['Anshar', 'Ark', 'Nomad', 'Rhea'].map(hull => ({id: hull, icon: 'ship', label: `Jump freighter: ${hull}`, patch: {self_haul_ship: hull},
       blurb: 'About 320,000 m³ per load. Range and isotopes from EVE’s data and your skills; your cyno alt and jump fatigue are not priced.'}))],
   match: st => ['Anshar', 'Ark', 'Nomad', 'Rhea'].includes(st.self_haul_ship) ? st.self_haul_ship : 'gate'},
  {id: 'anyway', title: 'Trip', q: 'Do you fly to the hub anyway?', when: st => !!st.use_self_haul,
   intro: 'If you already make this trip for other cargo, PI only takes up space: the trip’s time needn’t count against this plan. The cargo still has to fit in your loads.',
   options: [
     {id: 'charge', icon: 'clock', label: 'No, charge the trip', patch: {self_haul_anyway: false, self_haul_anyway_fuel: false}, blurb: 'The trip’s time (and a jump freighter’s isotopes) count against this plan.'},
     {id: 'anyway', icon: 'route', label: 'Yes, I fly there anyway', patch: {self_haul_anyway: true, self_haul_anyway_fuel: false}, blurb: 'No trip time or fuel is charged; the cargo still has to fit.'},
     {id: 'anyway_fuel', icon: 'route', label: 'Yes, but charge the isotopes', patch: {self_haul_anyway: true, self_haul_anyway_fuel: true}, blurb: 'No trip time is charged, but the jump freighter’s isotopes are.',
      only: st => st.self_haul_ship && st.self_haul_ship !== 'gate'}],
   match: st => !st.self_haul_anyway ? 'charge' : st.self_haul_anyway_fuel ? 'anyway_fuel' : 'anyway'},
].map(x => [x.id, x]));
const MAIN = STEPS.map((step, i) => i);
const RESULT = STEPS.length - 1;
const QUESTIONS = MAIN.length - 1;
// A step's fine-tune settings on screen now (one with `when` only while it applies), and all it holds.
const allExtrasOf = step => (step.extras || []).map(id => EXTRAS[id]);
const extrasOf = step => allExtrasOf(step).filter(x => !x.when || x.when(st));
// A result note or warning that names a fine-tune setting links to the step that holds it.
const hostOf = id => EXTRAS[id] ? STEPS.find(s => (s.extras || []).includes(id)) : STEPS.find(s => s.id === id);
EXTRAS.share.intro += ` <a href="/pi/plan/assumptions?expert=1#expert-sharing">Expert: how much an extra colony yields</a>`;
const routineOnly = step => step.isGoal || (step.id === 'cycle' && (!st.home_system || !st.selected_constellations?.length));
STEPS.find(s => s.id === 'sell').intro = 'The plan uses only your chosen selling route, after transport fees and your taxes. Local prices remain conditional until you verify an actual buyer. A buyback is valued with the terms you enter under “Your alliance or corp buyback”; AstraCore doesn’t know private arrangements' +
  (SELLER.name ? ` (${esc(SELLER.name)} sells: ${AC.pct(SELLER.sales_tax_pct, 2)} sales tax, ${AC.pct(SELLER.broker_fee_pct, 2)} broker fee).` : '.');

// ---- state ----------------------------------------------------------------------------------
// `st` is what the cards are planned with. Only an answer the user picked (or saw pre-selected) is saved.
const st = {...S};
if (st.home_system) { st.auto_area = false; st.hub_system = st.home_system; }
if (Array.isArray(st.product_blacklist)) st.product_blacklist = st.product_blacklist.join(', ');
const answered = new Set(S.answered || []);
const saved = {...st};     // what the server has: an answer left without Continue falls back to this
let cur = FLOW.resumeStep(STEPS, S);
if (!st.home_system) answered.delete('home');
const picks = {};          // step id -> option id chosen on this visit
const results = {};        // step id -> {option id: what-if result}, filled card by card
const complete = {};       // step id -> every card of its comparison is in
const resultBasis = {};    // step id -> FLOW.answersKey of the answers its stored cards were planned with (#408)
let seq = 0;
let comparisonRequest = null;
let compareOpen = false;   // the side-by-side table stays open across answers once opened
const answerDetailsOpen = new Set();
let saving = false;
const STEP_CONTEXT = {
  goal: 'Choose how much flying PI may ask. You can change this later.',
  cycle: 'Pick a restart schedule you can keep. The planner compares the income and effort.',
  home: 'Choose the system where you live, collect products and have corp support.',
  area: 'Every distance is measured from your home. The planner keeps that home as your drop-off.',
  tier: 'More processing saves cargo space, but factories need supplies.',
  buy: 'Buying inputs lets a few factory planets make P3 or P4. It ties up ISK until you sell.',
  sell: 'Choose how products reach a buyer from your home. The next steps value their answers with this route.',
};

// A "?" under a question's explanation, for the outcomes that surprise pilots (glossary.answers()).
// [answer key, question shown] per step; no question = the answer's own label.
const STEP_HELP = {
  area: [['dropoff'], ['isk', 'Why doesn’t a wider area always earn more?']],
  tier: [['tier']], buy: [['buy']], share: [['share']], fleet: [['fleet']], roam: [['roam']], chain: [['transfer']],
  sell: [["carrier"]], batch: [['batch']],
};
const stepHelp = step => (STEP_HELP[step.id] || []).map(([key, label]) => {
  const answer = key && HELP[key];
  return answer ? `<p class="help-line">${AC.helpFor(label ? {...answer, label} : answer, {glossary: GLOSSARY, showLabel: true})}</p>` : '';
}).join('');

const value = (step, r) => r && !r.error ? (step.metric === 'sell' ? r.sell_net_per_day : r.totals.isk_per_day) : null;
const optOf = (step, id) => (step.options || []).find(o => o.id === id);
// A fallback describes the current plan, not a narrower permission for the following questions.
const answerOf = (step, id) => optOf(step, id);

// Estimated minutes of trips per week for an answer (worked out with the plan, see planner/compare.py, #497): the
// time the planner weighs, so the same yardstick as the plan. Restarts and logins fit in any login (loginMinutes).
// How it adds up is behind the "?" on "Trips / week" (HELP.time, from glossary.time_note()).
function tripMinutes(o, r) {
  const f = r && !r.error ? r.facts : null;
  const m = f ? (f.minutes_on_trips ?? f.minutes_per_week) : null;
  return m == null ? Infinity : m;
}
const loginMinutes = r => (r && !r.error && r.facts ? r.facts.minutes_in_logins : null);
const HOUR_DEFAULT = PLAN_DATA.hour_defaults;   // settings.HOUR_DEFAULTS: the planner uses the same values
const goalId = () => STEPS[0].match(st);
// ISK an hour of extra trips has to earn for your goal (#464, #497): fixed per goal, the same weight the planner uses.
const iskPerHour = () => HOUR_DEFAULT[goalId()];
const goalLabel = () => (optOf(STEPS[0], goalId()) || {}).label || 'Balanced';

const net = (step, o, r) => value(step, r) - tripMinutes(o, r) / 7 / 60 * iskPerHour();   // ISK/day minus trip cost
const byEffort = (step, res) => step.options.filter(o => res[o.id] && !res[o.id].error)
  .sort((a, b) => tripMinutes(a, res[a.id]) - tripMinutes(b, res[b.id]));
const labelOf = step => { const o = answerOf(step, picks[step.id] ?? step.match(st)); return o ? o.label : (step.custom ? step.custom(st).label : 'custom'); };

// Buying: ISK tied up isn't a daily cost, so the suggestion is the smallest stake that earns at least
// BUY_ENOUGH of the best answer, not simply the biggest budget.
const BUY_ENOUGH = 0.9;
// An own-trip answer is never suggested, also when its trip doesn't pay and it hauls nothing at all (#448).
const ownTripAnswer = o => !!(o.patch && o.patch.use_self_haul);
// A plan that places no colony isn't an answer to suggest: "0 ISK for a few minutes" only wins on time cost when your
// hour value is so high that nothing on that route earns its time (its card says so, see emptyPlanNoteHTML).
const emptyPlan = r => !!(r && !r.error && r.totals && r.totals.colonies != null && !(+r.totals.colonies > 0));
const recommendationOptions = (step, res) => byEffort(step, res).filter(o => !res[o.id].self_haul && !ownTripAnswer(o) &&
  !res[o.id].home_sale_unverified && !emptyPlan(res[o.id]));
function recommend(step) {
  // How often you log in is yours to say (#497): restarts aren't weighed, so no answer is suggested there.
  const res = results[step.id]; if (!res || step.isGoal || step.logins) return null;
  const ok = recommendationOptions(step, res);   // unknown journey costs cannot justify an effort recommendation
  if (!ok.length) return null;
  if (step.id === 'buy') {
    const tied = o => res[o.id].totals.capital_isk || 0;
    const best = Math.max(...ok.map(o => net(step, o, res[o.id])));
    return [...ok].sort((a, b) => tied(a) - tied(b)).find(o => net(step, o, res[o.id]) >= BUY_ENOUGH * best - 1)?.id ?? ok[0].id;
  }
  return ok.reduce((a, o) => net(step, o, res[o.id]) > net(step, a, res[a.id]) + 1 ? o : a, ok[0]).id;
}

// ---- what is a difference worth mentioning ------------------------------------------------------
// ISK < 1% or < 0.5M/day, hauling < 5%, < 5 min/week of your time: not worth a word.
function diffs(step, a, b) {          // what answer b means compared with answer a
  const res = results[step.id], ra = res[a.id], rb = res[b.id];
  const out = {isk: 0, parts: []};
  const va = value(step, ra), vb = value(step, rb), dv = vb - va;
  if (!AC.aboutSame(va, vb)) out.isk = dv;
  const dm = tripMinutes(b, rb) - tripMinutes(a, ra);
  if (Math.abs(dm) >= 5) out.parts.push(`${duration(Math.abs(dm))} ${dm > 0 ? 'more' : 'less'} of trips a week`);
  const ta = ra.totals, tb = rb.totals;
  const dh = tb.m3_per_week - ta.m3_per_week;
  if (Math.abs(dh) >= 0.05 * Math.max(ta.m3_per_week, tb.m3_per_week, 1)) out.parts.push(`${m3(Math.abs(dh))} ${dh > 0 ? 'more' : 'less'} to haul a week`);
  const ds = tb.systems - ta.systems;
  if (ds) out.parts.push(`${Math.abs(ds)} ${ds > 0 ? 'more' : 'fewer'} system${Math.abs(ds) === 1 ? '' : 's'}`);
  const dc = (tb.capital_isk || 0) - (ta.capital_isk || 0);
  if (Math.abs(dc) >= 0.05 * Math.max(ta.capital_isk || 0, tb.capital_isk || 0, 1) && Math.abs(dc) >= 50e6)
    out.parts.push(`${isk(Math.abs(dc))} ${dc > 0 ? 'more' : 'less'} ISK tied up in inputs`);
  const df = tb.factories - ta.factories;
  if (df) out.parts.push(`${Math.abs(df)} ${df > 0 ? 'more' : 'fewer'} factory planet${Math.abs(df) === 1 ? '' : 's'}`);
  out.matters = !!(out.isk || out.parts.length);
  return out;
}
// Differences are weighed per day (value()) but said per week, like the time and hauling next to them.
const iskText = d => d.isk ? `${d.isk > 0 ? '+' : '−'}${isk(Math.abs(d.isk) * 7)} a week` : 'about the same ISK';
const sentence = d => iskText(d) + (d.parts.length ? ` for ${d.parts.join(', ')}` : '');

// ---- question route -------------------------------------------------------------------------
// One step after another; a step's fine-tune settings are part of it, never a stop of their own (#425).
const firstMainQuestion = () => MAIN.find(i => STEPS[i].options && !answered.has(STEPS[i].id)) ?? RESULT;
const nextIndex = (index = cur) => Math.min(index + 1, RESULT);
const backIndex = () => Math.max(0, cur - 1);
const questionPosition = () => cur + 1;

// ---- fine-tune: the settings that belong to a step (#425) --------------------------------------
// Collapsed under the step's answers: the summary says what is set now, and changing one plans the cards again,
// so the comparison always shows it. Continue saves it with the step's answer.
const fineTuneOpen = new Set();   // step ids whose Fine-tune stays open (opened, or reached from a result link)
const extraIntro = x => x.id === 'batch' && st.use_self_haul
  ? 'You make the trip yourself. Bigger batches mean fewer journeys, but more cargo to move: each load is an extra trip in the ship you choose below.'
  : x.intro;
function extraOptions(x) {
  const options = x.options.filter(o => !o.only || o.only(st)), m = x.match(st);
  if (x.custom && m != null && !options.some(o => o.id === m)) options.push({...x.custom(st), isCustom: true});
  return options;
}
// Your own couriers (#428): saved for the profile at once (also editable on Plan assumptions), then the cards are
// planned again with them. The server never takes them from a settings body, only from this form.
let ownCourierOpen = false;
const ownCouriers = () => st.own_couriers || [];
function ownCourierLine(c) {
  const parts = [c.min_fee ? `minimum ${AC.isk(c.min_fee)}` : '', `${AC.num(c.per_m3)} ISK/m³`,
    c.per_jump ? `${AC.isk(c.per_jump)} per jump × ${c.jumps}` : '', c.collateral_pct ? `${AC.pct(c.collateral_pct)} of collateral` : ''].filter(Boolean);
  return `${c.pickup} ${c.both_ways ? '⇄' : '→'} ${c.dest}: ${parts.join(' + ')}, up to ${AC.num(c.max_m3)} m³`;
}
function ownCouriersHTML() {
  const list = ownCouriers();
  const field = (name, label, attrs = '') => `<label>${label}<input name="${name}" autocomplete="off" ${attrs}></label>`;
  return `<fieldset class="fine-tune-part own-couriers-part" data-own-couriers>
    <legend>Your own couriers</legend>
    <p>Add a courier AstraCore doesn’t list, such as your corp’s freight service or a friend’s jump freighter. It is saved for your profile and the cards are planned again with it; per route the cheapest courier wins.</p>
    ${list.length ? `<ul class="own-couriers">${list.map(c => `<li><strong>${esc(c.name)}</strong>${c.corp_name ? ` <span class="muted">· contracts to ${esc(c.corp_name)}</span>` : ''}
      <div class="muted">${esc(ownCourierLine(c))}</div>
      <button type="button" class="outline secondary" data-remove-courier="${esc(c.id)}">Remove <span class="eve-name">${esc(c.name)}</span></button></li>`).join('')}</ul>` : ''}
    <details class="own-courier-edit" id="own-courier-add" ${ownCourierOpen ? 'open' : ''}><summary>Add a courier</summary>
      <form id="own-courier-form">
        <div class="grid own-courier-grid">
          ${field('name', 'Name', 'maxlength="60" required placeholder="e.g. Corp freight"')}
          ${field('pickup', 'Pickup system', `maxlength="100" required spellcheck="false" value="${esc(st.home_system || '')}"`)}
          <label>Destination<select name="dest"><option>Jita</option><option>Amarr</option></select></label>
          ${field('min_fee', 'Minimum fee (ISK)', 'inputmode="decimal" placeholder="0"')}
          ${field('per_m3', 'ISK per m³', 'inputmode="decimal" placeholder="0"')}
          ${field('collateral_pct', 'Collateral fee %', 'inputmode="decimal" placeholder="0"')}
          ${field('max_m3', 'Maximum m³ per contract', 'inputmode="decimal" required placeholder="e.g. 60000"')}
          ${field('per_jump', 'Price per jump (optional)', 'inputmode="decimal" placeholder="0"')}
          ${field('jumps', 'Jumps (optional, else looked up)', 'inputmode="numeric"')}
          ${field('corp_name', 'Corporation (optional, for contracts)', 'maxlength="60"')}
        </div>
        <label><input type="checkbox" role="switch" name="both_ways" checked> Also hauls back to the pickup at the same rates (for bought inputs)</label>
        <p class="bad" id="own-courier-error" role="status"></p>
        <button type="submit">Add courier</button>
      </form>
    </details>
    <p class="muted"><small>Fee: the higher of the minimum fee or m³ × ISK per m³ + jumps × price per jump + collateral × collateral fee. <a href="${esc(SETTINGS_URL)}#own-couriers">Edit your couriers on Plan assumptions</a>.</small></p>
  </fieldset>`;
}
async function saveOwnCourier(step, body) {
  const result = await AC.post(API + '/couriers', body);
  if (result.superseded) return;
  if (result.error) {
    if ($('own-courier-error')) $('own-courier-error').textContent = result.error;
    else setHint(result.error);
    return;
  }
  st.own_couriers = saved.own_couriers = result.own_couriers || [];
  ownCourierOpen = false;
  fineTuneOpen.add(step.id);
  $('fine-tune').outerHTML = fineTuneHTML(step);
  wireFineTune(step);
  setHint([body.remove ? 'Courier removed.' : 'Courier saved.', ...(result.notes || [])].join(' '));
  load(step);   // the cards are planned again with the courier
}
function wireOwnCouriers(step, box) {
  const add = box.querySelector('#own-courier-add');
  if (add) add.addEventListener('toggle', () => { ownCourierOpen = add.open; });
  box.querySelectorAll('[data-remove-courier]').forEach(button => button.onclick = () => {
    if (!saving) saveOwnCourier(step, {remove: button.dataset.removeCourier});
  });
  const form = box.querySelector('#own-courier-form');
  if (form) form.onsubmit = event => {
    event.preventDefault();
    if (saving) return;
    const courier = Object.fromEntries(new FormData(form));
    courier.both_ways = !!form.querySelector('[name="both_ways"]').checked;
    saveOwnCourier(step, {courier});
  };
}

// Products you use yourself (#509): kept up to the amount, at what buying them would cost you; saved at once, then the
// cards are planned again. "Coolant 3000, Mechanical Parts 1500", units a week.
const keepList = () => (Array.isArray(st.keep_products) ? st.keep_products : String(st.keep_products || '').split(','))
  .map(x => String(x).trim()).filter(Boolean);
function keepHTML() {
  return `<fieldset class="fine-tune-part keep-part" data-keep>
    <legend>Products you use yourself</legend>
    <p>For your own industry: name a product and how many you use a week. Up to that amount the planner counts it at what buying it and bringing it to your drop-off would cost you, and keeps it out of your selling batches. Anything beyond it is sold as usual.</p>
    <form id="keep-form" class="keep-form">
      <label>Product and units a week, separated by commas
        <input name="keep" autocomplete="off" spellcheck="false" maxlength="600" placeholder="e.g. Coolant 3000, Mechanical Parts 1500" value="${esc(keepList().join(', '))}"></label>
      <button type="submit" class="outline">${keepList().length ? 'Update' : 'Keep these'}</button>
    </form>
  </fieldset>`;
}
function wireKeep(step, box) {
  const form = box.querySelector('#keep-form');
  if (!form) return;
  form.onsubmit = async event => {
    event.preventDefault();
    if (saving) return;
    const list = String(form.keep.value || '').split(',').map(x => x.trim()).filter(Boolean);
    const result = await AC.post(API + '/save', {keep_products: list});
    if (!result.ok) { setHint('Not saved'); return; }
    st.keep_products = saved.keep_products = list;
    fineTuneOpen.add(step.id);
    $('fine-tune').outerHTML = fineTuneHTML(step);
    wireFineTune(step);
    setHint(list.length ? 'Saved: the cards are planned again with what you use yourself.' : 'Saved: nothing is kept for yourself.');
    load(step);
  };
}

function fineTuneHTML(step) {
  const extras = extrasOf(step);
  if (!extras.length) return '';
  const own = step.id === 'sell' ? ` · Own couriers: ${ownCouriers().length ? ownCouriers().map(c => esc(c.name)).join(', ') : 'none'}` +
    (keepList().length ? ` · For yourself: ${esc(keepList().join(', '))}` : '') : '';
  return `<details class="question-explainer fine-tune" id="fine-tune" ${fineTuneOpen.has(step.id) ? 'open' : ''}>
    <summary>Fine-tune <span class="muted">· ${extras.map(x => `${esc(x.title)}: ${esc(labelOf(x))}`).join(' · ')}${own}</span></summary>
    ${extras.map(x => {
      const now = x.match(st), options = extraOptions(x), current = options.find(o => o.id === now);
      return `<fieldset class="fine-tune-part" data-extra="${esc(x.id)}">
        <legend>${esc(x.q)}</legend>
        <p>${extraIntro(x)}</p>
        ${x.id === 'chain' && autoTeamwork(st) ? '<p>This is on right now because your plan may build factories: one character’s miners rarely make every input they need. Pick an answer to decide yourself.</p>' : ''}
        <div class="fine-tune-options" role="radiogroup" aria-label="${esc(x.q)}">${options.map(o =>
          `<button type="button" class="outline${o.id === now ? ' on' : ''}" role="radio" aria-checked="${o.id === now}"
            data-extra-option="${esc(JSON.stringify(o.id))}">${esc(o.label)}</button>`).join('')}</div>
        ${current && current.blurb ? `<p class="muted fine-tune-blurb">${esc(current.blurb)}</p>` : ''}
        ${stepHelp(x)}
      </fieldset>`;
    }).join('')}
    ${step.id === 'sell' ? ownCouriersHTML() + keepHTML() : ''}
  </details>`;
}
function wireFineTune(step) {
  const box = $('fine-tune');
  if (!box || !box.addEventListener) return;
  box.addEventListener('toggle', () => { if (box.open) fineTuneOpen.add(step.id); else fineTuneOpen.delete(step.id); });
  if (step.id === 'sell') { wireOwnCouriers(step, box); wireKeep(step, box); }
  box.querySelectorAll('[data-extra-option]').forEach(button => button.onclick = () => {
    if (saving) return;
    const x = EXTRAS[button.closest('[data-extra]').dataset.extra], id = JSON.parse(button.dataset.extraOption);
    const o = extraOptions(x).find(option => option.id === id);
    if (!o || x.match(st) === id && picks[x.id] !== undefined) return;
    picks[x.id] = id;
    Object.assign(st, o.patch);
    fineTuneOpen.add(step.id);
    box.outerHTML = fineTuneHTML(step);
    wireFineTune(step);
    $('fine-tune')?.querySelector(`[data-extra="${x.id}"] .on`)?.focus();
    load(step);   // the cards are planned with every setting on screen
  });
}

// ---- your buyback (#430): entered on the Selling step, saved at once, then the answers are compared again ----
let BUYBACK_FORM = Object.fromEntries(Object.entries(S).filter(([k]) => k.startsWith('buyback_')));
let buybackOpen = false;
function buybackHTML(step) {
  if (step.id !== 'sell' || routineOnly(step)) return '';
  const f = BUYBACK_FORM, own = !!String(f.buyback_name || '').trim();
  const refused = new Set((f.buyback_refused || []).map(Number));
  const field = (name, label, attrs = '') =>
    `<label>${label}<input name="${name}" value="${esc(f[name] ?? '')}" autocomplete="off" ${attrs}></label>`;
  return `<details class="question-explainer buyback-setup" id="buyback-setup" ${buybackOpen ? 'open' : ''}>
    <summary>Your alliance or corp buyback <span class="muted">· ${esc(FLOW.buybackSummary(SELL_COVERAGE.buyback))}</span></summary>
    <form id="buyback-form" class="buyback-form">
      <p>Sell to a buyback instead of hauling? Enter its terms and the answers above include it. AstraCore can’t check that you may use it or what it accepts.</p>
      <div class="grid">
        ${field('buyback_name', 'Name', 'maxlength="60" required placeholder="Alliance buyback"')}
        ${field('buyback_location', 'Station or system <small class="muted">(empty = your drop-off)</small>', 'maxlength="100"')}
      </div>
      <div class="grid">
        ${field('buyback_pct_p1', 'P1: % of Jita buy', 'inputmode="decimal" pattern="[0-9]+([.,][0-9]+)?"')}
        ${field('buyback_pct', 'P2–P4: % of Jita buy', 'inputmode="decimal" pattern="[0-9]+([.,][0-9]+)?"')}
      </div>
      <fieldset class="buyback-refused"><legend>Tiers it refuses</legend>${[1, 2, 3, 4].map(t =>
        `<label><input type="checkbox" name="buyback_refused" value="${t}" ${refused.has(t) ? 'checked' : ''}> P${t}</label>`).join('')}</fieldset>
      <div class="grid">
        ${field('buyback_contract_to', 'Contract to <small class="muted">(empty = its name)</small>', 'maxlength="100"')}
        ${field('buyback_site', 'Appraisal or terms page <small class="muted">(optional)</small>', 'type="url" maxlength="300" placeholder="https://"')}
      </div>
      <div class="buyback-actions"><button type="submit">Save buyback</button>${own ? '<button type="button" class="outline secondary" id="buyback-clear">Remove</button>' : ''}
        <span class="muted" id="buyback-status" role="status" aria-live="polite"></span></div>
    </form>
  </details>`;
}
function wireBuyback(step) {
  const box = $('buyback-setup');
  if (!box || !box.addEventListener) return;
  box.addEventListener('toggle', () => { buybackOpen = box.open; });
  const status = text => { if ($('buyback-status')) $('buyback-status').textContent = text; };
  const send = async body => {
    if (saving) return;
    status('Saving…');
    const r = await AC.post(API + '/buyback', body);
    if (r.superseded) return;
    if (r.error) { status(r.error); return; }
    BUYBACK_FORM = r.settings;
    Object.assign(st, r.settings);
    Object.assign(saved, r.settings);
    SELL_COVERAGE = {...SELL_COVERAGE, buyback: r.buyback && (!r.buyback.home_only || SELL_COVERAGE.local) ? r.buyback : false};
    if (!SELL_COVERAGE.buyback && picks[step.id] === 'buyback') delete picks[step.id];
    buybackOpen = true;
    showQuestion(step);   // the buyback answer appears, changes or goes, and every answer is compared again
    status(body.clear ? 'Removed.' : 'Saved.');
  };
  $('buyback-form').onsubmit = event => {
    event.preventDefault();
    const d = new FormData($('buyback-form'));
    send({...Object.fromEntries(['buyback_name', 'buyback_location', 'buyback_pct_p1', 'buyback_pct', 'buyback_contract_to', 'buyback_site']
      .map(k => [k, String(d.get(k) ?? '').trim()])), buyback_refused: d.getAll('buyback_refused')});
  };
  if ($('buyback-clear')) $('buyback-clear').onclick = () => send({clear: true});
}

// ---- tracker --------------------------------------------------------------------------------
function drawTrack() {
  const mainSteps = MAIN.map(i => STEPS[i]);
  const reachPosition = Math.max(MAIN.indexOf(cur), AC.tourReach(mainSteps, answered));
  const done = mainSteps.filter(s => s.options && answered.has(s.id)).length;
  const lockSteps = mainSteps.map(s => ({id: s.id, title: s.title, answered: answered.has(s.id), result: s.id === 'plan'}));
  $('track').innerHTML = MAIN.map((i, position) => {
    const s = STEPS[i], result = i === RESULT;
    const isDone = i !== cur && answered.has(s.id);
    const ans = s.options && answered.has(s.id) && i !== cur ? labelOf(s) : '';
    const dot = result ? AC.icon('layers') : (isDone ? AC.icon('check') : position + 1);
    const locked = i !== cur && (position > reachPosition || saving);
    // A step that can't be opened yet says why (Finish the Area step first): on the button and when tried.
    const reason = locked ? (FLOW.trackLockReason(lockSteps, position, {saving}) || 'Answer the current question first') : '';
    const hint = i === cur ? '' : locked ? ` (locked: ${reason})` : i > cur ? ' (jump ahead)' : ' (change)';
    return `<li class="${isDone ? 'done' : i === cur ? 'cur' : ''} ${result ? 'result' : ''} ${locked ? 'locked' : ''}" data-i="${i}">
      <button type="button" ${locked ? 'aria-disabled="true"' : ''} ${i === cur ? 'aria-current="step"' : ''} data-reason="${esc(reason)}"
        ${locked ? `title="${esc(reason)}"` : ''} aria-label="${esc(s.title)}${ans ? ': ' + esc(ans) : ''}${esc(hint)}">
      <span class="dot">${dot}</span><span class="lbl">${s.title}</span><span class="ans">${esc(ans)}</span>
      </button></li>`;
  }).join('');

  const position = Math.max(0, MAIN.indexOf(cur));
  $('track').style.setProperty('--progress-scale', String(FLOW.progressScale(position, QUESTIONS)));
  $('progress-label').textContent = cur === RESULT ? 'Your flight plan'
    : `Setup ${Math.round(done / QUESTIONS * 100)}% complete · ${QUESTIONS - done} main question${QUESTIONS - done === 1 ? '' : 's'} remaining`;
  // The one place the step number is shown (the question card no longer repeats it).
  $('step-name').textContent = cur === RESULT ? STEPS[cur].title : `Step ${questionPosition()} of ${QUESTIONS} · ${STEPS[cur].title}`;

  $('track-reason').textContent = '';
  document.querySelectorAll('.track li button').forEach(button => {
    const i = +button.parentElement.dataset.i;
    if (i === cur) return;
    const reason = button.dataset.reason;
    // A locked step says why when it's tried (and in its tooltip), not on every hover.
    button.onclick = () => { if (reason) { $('track-reason').textContent = reason; setHint(reason); } else navigate(i); };
  });
}

// Leave the current question for step `target` (Back, the tracker or a chip). A compared answer is
// kept; one that wasn't compared yet, or never confirmed, falls back to the saved answer.
// Later answers are never cleared: a step whose saved answer no longer works says so when opened.
async function navigate(target) {
  if (saving || target === cur) return;
  const step = STEPS[cur];
  if (step.id === 'home') { go(target); return; }
  if (!step.options) { go(target); return; }
  const pick = picks[step.id], o = answerOf(step, pick), res = results[step.id] || {};
  const valid = !!o && (step.isGoal || !!(res[pick] && !res[pick].error));
  const patches = [o, ...extrasOf(step).map(x => picks[x.id] !== undefined && answerOf(x, picks[x.id]))].filter(Boolean);
  const changed = patches.some(p => Object.entries(p.patch).some(([k, v]) => JSON.stringify(saved[k]) !== JSON.stringify(v)));
  const action = AC.tourLeave({forward: target > cur, valid, wasAnswered: answered.has(step.id), changed});
  if (action === 'revert') revert(step);
  if (action === 'save' && !(await commit(step, target))) return;
  go(target);
}
// Leaving without Continue: the step's answer and its fine-tune settings fall back to what is saved.
function revert(step) {
  for (const q of [step, ...allExtrasOf(step)]) {
    for (const o of q.options) for (const k of Object.keys(o.patch)) st[k] = saved[k];
    delete picks[q.id];
  }
}

// ---- a question -----------------------------------------------------------------------------
function go(i, focus = true) {
  if (saving) return;
  seq++;
  comparisonRequest?.abort();
  const from = cur;
  cur = Math.max(0, Math.min(STEPS.length - 1, i));
  const visit = seq;
  AC.post(API + '/save', {guide_step: cur}).then(r => {
    if (r.error && visit === seq) saveStatus('Position not saved. Continue to retry.');
  });
  // After the first question the hero folds to one line on phones, so the question starts on the first screen.
  document.body.classList.toggle('guide-later', cur > 0);
  drawTrack();
  STEPS[cur].id === 'plan' ? showPlan() : showQuestion(STEPS[cur]);
  if (focus) {
    slideIn($('q'), FLOW.stepDirection(from, cur));   // the one step transition: transform/opacity only, layout stays put
    const title = $('question-title');
    if (title) title.focus({preventScroll: true});
    if (AC.tourScroll({top: $('q').getBoundingClientRect().top, viewport: window.innerHeight}))
      $('q').scrollIntoView({block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
  }
}

// A short slide in the direction of travel (a later step comes in from the right, an earlier one from the
// left). Off under prefers-reduced-motion. Transform and opacity only, so the scroll after it lands where it aims.
function slideIn(el, direction) {
  if (!el || !el.animate || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  el.getAnimations().forEach(animation => animation.cancel());
  const dx = direction === 'forward' ? 24 : direction === 'back' ? -24 : 0;
  el.animate([{opacity: 0.2, transform: `translateX(${dx}px)`}, {opacity: 1, transform: 'none'}],
    {duration: 200, easing: 'cubic-bezier(.2, .7, .3, 1)'});
}

// The first steps say early which characters the planner will leave out, and where to see what to train.
function blockedNote() {
  if (!BLOCKED) return '';
  return `<div class="flash warn" id="blocked-note">${AC.icon('triangle-alert')}<span>${BLOCKED} character${BLOCKED === 1 ? '' : 's'} can’t be planned yet · ` +
    '<a href="#characters-panel" id="see-characters">see Characters in this plan</a></span></div>';
}

// The brief note next to "Answers save as you continue": Saving… then Saved, which fades after a moment.
let saveStatusTimer = null;
function saveStatus(text, {fade = false} = {}) {
  clearTimeout(saveStatusTimer);
  const el = $('save-status');
  el.textContent = text;
  el.classList.toggle('is-saved', text === 'Saved');
  if (fade) saveStatusTimer = setTimeout(() => { if (el.textContent === text) { el.textContent = ''; el.classList.remove('is-saved'); } }, 2500);
}

function setHint(text) {
  if ($('navhint')) $('navhint').textContent = text;
  $('wizard-status').textContent = text;
}

// No courier, trade hub or home market serves the drop-off, and the pilot hasn't chosen to haul themselves.
// That's a Selling question: it never blocks the earlier steps. Their comparisons assume the pilot's own trip
// (and say so), and Selling, where it's the only way left, is where it's chosen and saved.
function needsOwnTrip() {
  return !st.auto_area && !!st.selected_constellations?.length && !SELL_COVERAGE.local && !SELL_COVERAGE.courier && !SELL_COVERAGE.trade_hub && !st.use_self_haul;
}
// The answers comparisons start from. Before Selling is answered: the pilot's own trip when nothing else reaches
// a market, and for Products and Buying the best-paying route the drop-off has (#391, see cardSelling).
function compareBase(step) {
  const base = {...st, ...(step && step.id !== 'buy' ? buyBeforeAnswer() : {})};
  if (!answered.has('sell')) {
    if (needsOwnTrip()) return {...base, ...SELL.self};
    if (step && MARKET_STEPS.has(step.id) && cardSelling().route === 'best') return {...base, ...SELL.orders};
  }
  return base;
}
// Buying comes last: until it is answered, no step's cards plan with a budget nobody chose (#530, #540). Buying with
// no limit (the saved default) valued a P4 card on tens of billions of ISK tied up; they assume the middle Buying
// answer instead, and say so (marketAccessHTML). A budget the pilot set, or buying off, stays as it is.
const BUY_ASSUMED = {buy_inputs: true, input_budget_isk: 5e9};
const buyBeforeAnswer = () => !answered.has('buy') && st.buy_inputs && !(+st.input_budget_isk) ? BUY_ASSUMED : {};
function sellAnswerLabel() {
  const step = STEPS.find(s => s.id === 'sell');
  const id = step.match(st) === 'self_own' ? 'self' : step.match(st);
  const o = (step.allOptions || step.options).find(x => x.id === id);
  return o ? (SELL_COVERAGE.trade_hub && !SELL_COVERAGE.courier ? atHubOption(o).label : o.label) : '';
}
function cardSelling() {
  const sellAnswered = answered.has('sell');
  return FLOW.cardSelling(SELL_COVERAGE, {sellAnswered, sellLabel: sellAnswered ? sellAnswerLabel() : '', ownTrip: needsOwnTrip()});
}
function ownTripNoteHTML(step) {
  if (!needsOwnTrip() || routineOnly(step)) return '';
  return step.id === 'sell'
    ? '<div class="flash warn" id="own-trip-note"><div><strong>No courier serves this drop-off.</strong><p>You can haul to Jita or Amarr yourself: pick that below and confirm. The trip is estimated for your ship (under Fine-tune); loss risk is not priced.</p></div></div>'
    : '<p class="muted own-trip-note" id="own-trip-note">No courier serves this drop-off, so these estimates assume you haul to Jita or Amarr yourself. You choose how to sell at the Selling step.</p>';
}
// Products and Buying start by saying which markets value their cards (#377), with the Selling answer (#425),
// and when no courier or trade hub is reachable, why higher tiers or bigger budgets can't change the plan.
const MARKET_STEPS = new Set(['tier', 'buy']);
function marketAccess() {
  return FLOW.marketAccess(SELL_COVERAGE, {home: st.home_system || st.hub_system || '', homeMarket: HOME_MARKET,
    selfHaul: !!compareBase().use_self_haul});
}
function marketAccessHTML(step) {
  if (!MARKET_STEPS.has(step.id) || !st.selected_constellations?.length) return '';
  const access = marketAccess();
  if (!access.summary) return '';
  const buying = step.id === 'tier' && buyBeforeAnswer() === BUY_ASSUMED
    ? ` Until you choose at Buying, these cards may buy inputs with up to ${isk(BUY_ASSUMED.input_budget_isk)} ISK tied up.` : '';
  const assumed = cardSelling().text + buying;
  return `<p class="market-access${access.limited ? ' limited' : ''}" id="market-access">${AC.icon(access.limited ? 'store' : 'truck')}<span>${esc(access.summary)}${assumed ? ` ${esc(assumed)}` : ''}</span></p>`;
}
// The answers here leave the plan as it is because nothing outside the home market is reachable: say why.
function cannotChangeHTML(step, res) {
  if (!MARKET_STEPS.has(step.id) || !complete[step.id]) return '';
  const access = marketAccess();
  if (!access.limited) return '';
  const rows = step.options.map(o => res[o.id] && !res[o.id].error
    ? {value: value(step, res[o.id]), mix: res[o.id].mix, capital: res[o.id].totals.capital_isk} : null);
  const alike = FLOW.alikeAnswers(rows, AC.aboutSame);
  if (!alike) return '';
  const lead = alike === 'all' ? 'None of these answers changes your plan.' : 'Higher answers here don’t change your plan.';
  // The unverified home market is already said on the cards (or once under them): not again here.
  return `<div class="advice" id="market-limit"><h6>${AC.icon('store')} ${lead}</h6><p>${esc(access.why)}</p></div>`;
}
// The answers a question shows with the current answers `st`: the selling routes this drop-off has, and
// "your current setting" when it matches none of the usual answers.
function stepOptions(step) {
  let options = step.options.filter(o => !o.isCustom);
  if (step.id === 'sell') {
    step.allOptions ||= [...options];
    options = step.allOptions.filter(o => o.id === 'self' ||
      (o.id === 'nohaul' ? SELL_COVERAGE.local : o.id === 'buyback' ? SELL_COVERAGE.buyback : SELL_COVERAGE.courier || SELL_COVERAGE.trade_hub));
    const bb = FLOW.buybackOption(SELL_COVERAGE.buyback);   // named after the pilot's buyback (#430)
    if (bb) options = options.map(o => o.id === 'buyback' ? {...o, ...bb} : o);
    if (SELL_COVERAGE.trade_hub && !SELL_COVERAGE.courier) options = options.map(o => atHubOption(o));
    const stage = stageText(SELL_COVERAGE.stage);
    if (stage)
      options = options.map(o => o.id === 'courier' || o.id === 'orders' ? {...o, blurb: `${stage} to Jita / Amarr. ${o.blurb} Your trip to the pickup counts in your time.`} : o);
    options = splitCourier(splitSelfHaul(options));
  }
  const m = step.match(st);
  if (step.custom && m != null && !options.some(o => o.id === m))
    options.push({...step.custom(st), isCustom: true});
  return options;
}
// Home in Jita or Amarr with no courier from there: the answers sell where you are, and your own trip only goes to the
// other hub. No answer names a courier that wouldn't carry anything.
function atHubOption(o) {
  const here = st.hub_system || st.home_system || 'the trade hub';   // the drop-off decides where you sell
  const other = here === 'Jita' ? 'Amarr' : here === 'Amarr' ? 'Jita' : 'the other trade hub';
  if (o.id === 'courier') return {...o, label: 'Sell at the trade hub', blurb: 'Your drop-off is already at a trade hub. Sell to buy orders there.'};
  if (o.id === 'orders') return {...o, icon: 'trending-up', label: 'List sell orders at the trade hub',
    blurb: `Better prices than buy orders in ${here}, but you list orders and update them when undercut.`};
  if (o.id === 'self') return {...o, label: `Sell here, or haul to ${other} myself`,
    blurb: `Sell to buy orders in ${here}, or take what pays better in ${other} there yourself. The trip is estimated for your ship (under Fine-tune); loss risk is not priced.`};
  return o;
}
// No courier picks up at the drop-off but one does a few jumps away (selling.coverage()["stage"]).
function stageText(stage) {
  if (!stage || !stage.pickup) return '';
  const n = +stage.jumps || 0;
  const who = stage.provider && stage.provider !== 'courier' ? `${stage.provider} courier` : 'the courier';
  return `Stage at ${stage.pickup} (${n} jump${n === 1 ? '' : 's'}), then ${who}`;  // escaped where shown
}
// Hauling yourself with bought inputs can turn into hauling other people's P1-P3 by the freighter load (#379).
// When the Buying answer (as saved) buys inputs, Selling shows the own trip twice: own production only, and
// with bought inputs. Every other selling answer keeps the Buying answer, so picking one after "own
// production only" restores it. null = Buying is own production already: one own-trip answer.
function sellBuyPatch() {
  return saved.buy_inputs && answered.has('buy') ? {buy_inputs: true, input_budget_isk: +saved.input_budget_isk || 0} : null;
}
function splitSelfHaul(options) {
  const buy = sellBuyPatch();
  if (!buy) return options;
  return options.flatMap(o => o.id !== 'self' ? [{...o, patch: {...o.patch, ...buy}}] : [
    {...o, id: 'self_own', label: 'Haul myself, own production only', patch: {...SELL.self, buy_inputs: false, input_budget_isk: 0},
     blurb: 'Haul only what your own planets make. Picking this also sets Buying to own production.'},
    {...o, label: 'Haul myself, with bought inputs', patch: {...SELL.self, ...buy},
     blurb: 'Your Buying answer stays: you also haul the inputs your factories buy. Check the cargo per trip.'}]);
}

// The same for couriers (#390): bought inputs come in by courier too, often more m³ than one contract takes.
// One "own production only" card for the courier answer the current answers use (sell orders or buy orders).
function splitCourier(options) {
  const buy = sellBuyPatch();
  if (!buy) return options;
  const id = Object.entries(SELL.orders || {}).every(([f, v]) => !!st[f] === v) ? 'orders' : 'courier';
  const at = options.findIndex(o => o.id === id);
  if (at < 0) return options;
  const o = options[at];
  return [...options.slice(0, at + 1), {...o, id: 'courier_own', label: `${o.label}, own production only`,
    patch: {...SELL[id], buy_inputs: false, input_budget_isk: 0},
    blurb: 'The courier carries only what your own planets make, no bought inputs. Picking this also sets Buying to own production.'},
    ...options.slice(at + 1)];
}

// While the pilot reads this question, the server plans the next question's cards with the answer picked
// here, at low priority (only in a free planner slot; a newer pick replaces the request). Continue then
// usually finds every card already planned.
let prefetchTimer = null;
function prefetchNext(step) {
  clearTimeout(prefetchTimer);
  const next = STEPS[nextIndex(STEPS.indexOf(step))];
  if (!next || next.id === 'home' || !next.options || !st.home_system || !st.selected_constellations?.length) return;
  prefetchTimer = setTimeout(() => {
    if (STEPS[cur] !== step || saving) return;
    AC.post(API + '/whatif', {base: compareBase(next), prefetch: true,
      options: stepOptions(next).map(o => ({id: o.id, patch: o.patch}))});
  }, 400);
}

// "2 pilots ahead of you, about 10 s" while this comparison waits for a planner slot.
function queueText(q) {
  if (!q || !q.ahead) return 'Comparing setups with your characters…';
  const wait = q.eta >= 90 ? `${Math.round(q.eta / 60)} min` : `${Math.max(1, q.eta)} s`;
  return `AstraCore is busy: ${q.ahead} pilot${q.ahead === 1 ? '' : 's'} ahead of you, about ${wait}. Answers appear as they are ready.`;
}

// Save a checked home (GET /home's answer) with a travel range and the answered steps: used by the Home step and
// by "Use this" in the result's where-to-run comparison. Every comparison was planned from the old home: drop them.
async function saveHome(data, range, nextAnswered, guideStep) {
  const patch = {home_system: data.home_system, hub_system: data.home_system, auto_area: false,
    selected_constellations: data.selected_constellations, ...range,
    answered: [...nextAnswered], guide_step: guideStep};
  const result = await AC.post(API + '/save', patch);
  if (result.error || !result.ok) throw new Error(result.error || 'Could not save your home. Try again.');
  Object.assign(st, patch); Object.assign(saved, patch);
  answered.clear(); nextAnswered.forEach(id => answered.add(id));
  SELL_COVERAGE = data.selling_coverage;
  if ($('home-context')) $('home-context').textContent = '· home ' + data.home_system;
  Object.keys(results).forEach(id => delete results[id]);
  Object.keys(complete).forEach(id => delete complete[id]);
  Object.keys(picks).forEach(id => delete picks[id]);
}

function showHome(step) {
  $('q').dataset.step = 'home';
  $('q').innerHTML = `<h2 id="question-title" tabindex="-1">Where are you based?</h2>
    <p class="intro">Choose the system where you live, collect products and have corp support.</p>
    <p>Your home anchors every travel comparison and stays your collection and shipping point. Alliance sovereignty does not choose a different base for you.</p>
    <form id="home-form">
      <label for="home-system">Home system</label>
      <div class="system-picker">
        <input id="home-system" name="home_system" value="${esc(st.home_system || '')}" maxlength="100" autocomplete="off" spellcheck="false" required placeholder="Start typing a system name" aria-describedby="home-system-help">
        <ul id="home-system-list" class="system-list" aria-label="Matching systems" hidden></ul>
      </div>
      <p id="home-system-status" class="sr-only" aria-live="polite"></p>
      <p class="muted" id="home-system-help">Type two or more letters: your area and courier pickups are listed first. Next you choose how to sell from here, then how far to travel for colonies.</p>
      <p id="home-error" class="bad" role="status"></p>
      <section id="home-reach" class="home-reach" aria-live="polite" hidden></section>
      <div class="nav"><button type="button" class="outline" id="back">Back</button><button type="submit" id="home-next">Continue</button></div>
    </form>`;
  $('back').onclick = () => { if (!saving) go(backIndex()); };
  let reachFor = null;
  const reach = name => {
    if (name !== reachFor) { reachFor = name; loadHomeReach(name); }
  };
  $('home-system').onchange = () => reach($('home-system').value.trim());
  if (st.home_system) reach(st.home_system);
  if (AC.systemPicker && $('home-system').addEventListener) {
    const systems = (q, signal) => fetch(API + '/home/systems?' + new URLSearchParams({q}), {credentials: 'same-origin', signal})
      .then(r => r.ok ? r.json() : {systems: []}).then(d => d.systems || []);
    AC.systemPicker.attach($('home-system'), $('home-system-list'), $('home-system-status'), {search: systems, onPick: reach});
    systems('').catch(() => {});   // starts loading the full system list on the server, if it's missing
  }
  $('home-form').onsubmit = async event => {
    event.preventDefault();
    if (saving) return;
    basesRequest?.abort();
    const name = $('home-system').value.trim();
    if (!name) { $('home-error').textContent = 'Enter your home system.'; return; }
    saving = true;
    $('home-next').disabled = true;
    $('back').setAttribute('aria-disabled', 'true');
    $('home-error').textContent = '';
    saveStatus('Checking home…');
    const visit = seq;
    try {
      const response = await fetch(API + '/home?' + new URLSearchParams({name}), {credentials: 'same-origin'});
      const data = await response.json();
      if (visit !== seq) return;
      if (!response.ok || data.error) throw new Error(data.error || 'Could not check your home system. Try again.');
      const changed = data.home_system !== saved.home_system;
      const nextAnswered = new Set(answered);
      nextAnswered.add('home');
      if (changed) { nextAnswered.delete('area'); nextAnswered.delete('sell'); }
      await saveHome(data, {max_jumps: Math.min(6, +st.max_jumps)}, nextAnswered, nextIndex());
      saving = false;
      saveStatus('Saved', {fade: true});
      go(nextIndex());
    } catch (error) {
      if (visit !== seq) return;
      saving = false;
      $('home-next').disabled = false;
      $('back').setAttribute('aria-disabled', 'false');
      $('home-error').textContent = error.message || 'Could not check your home system. Try again.';
      saveStatus('Home not saved');
    }
  };
}

// A card's own controls (its "More figures" toggle, "?" buttons, links) only do their own job: they never
// pick or move the selection. Anywhere else on the card, open figures included, picks it.
const CARD_CONTROLS = 'summary, button, a, input, select, textarea, label';
function ownControl(card, target) {
  const control = target?.closest?.(CARD_CONTROLS);
  return !!control && control !== card && (!card.contains || card.contains(control));
}

// ---- Home: markets from here (#378); the result: "Could another base earn more?" (#393, #425) -------
// Home only says what a home reaches. The where-to-run comparison waits for the result: each option is a real plan
// with every answer (planner/bases.py decision), so it never shows figures that later answers would change.
let homeReachSeq = 0, basesRequest = null;
const jumpsText = n => `${n} jump${n === 1 ? '' : 's'}`;
const hoursText = m => m == null ? '–' : `${(m / 60).toFixed(m < 600 ? 1 : 0)} h`;
const WHERE_TITLE = {stay: o => `Stay at ${o.system}`, best_area: () => 'Best area in your space',
  courier: o => o.best_area ? 'Courier pickup, also the best area' : 'Next to the courier pickup',
  wider: o => `Best within ${jumpsText(o.max_jumps)} of home`};
const rangeText = o => o.max_jumps ? `colonies up to ${jumpsText(o.max_jumps)} out${o.max_systems ? `, at most ${o.max_systems} systems` : ''}`
  : 'colonies in that system only';
const signedIsk = v => `${v >= 0 ? '+' : '−'}${isk(Math.abs(v) * 7)} a week`;   // v: ISK/day, said per week
const minutesDiff = m => Math.abs(m) < 5 ? 'about the same time' : `about ${Math.round(Math.abs(m))} min a week ${m > 0 ? 'more' : 'less'}`;

function homeReachHTML(data) {
  const r = data.reach, c = r.courier, market = r.home_market;
  const marketText = market.local
    ? `${esc(market.label)} regional buy orders. An estimate: confirm a buyer’s location and order range.`
    : `Not in ${esc(market.label || 'the home market')}. Local sales are not priced from here.`;
  const atHub = !!r.trade_hub.at_hub;
  const courierText = c
    ? `${esc(c.system)}${c.jumps ? `, ${jumpsText(c.jumps)} from home` : ' (your home)'} · ${esc(c.provider)} to ${c.hubs.map(esc).join(' and ')}`
    : atHub ? `Not needed: you sell in ${esc(r.trade_hub.name)}. ${r.trade_hub.name === 'Jita' ? 'Amarr' : 'Jita'} only if you haul yourself.`
    : 'None found near this home. Selling at Jita or Amarr means hauling yourself.';
  const hubText = r.trade_hub.at_hub ? `You are at ${esc(r.trade_hub.name)}.`
    : r.trade_hub.by_courier ? `Jita / Amarr buy orders, by courier from ${esc(c.system)}.`
    : 'Jita / Amarr only if you haul yourself.';
  return `<h3>From ${esc(data.home_system)}</h3>
    <dl class="home-reach-list">
      ${atHub && !market.local ? '' : `<div><dt>Home market</dt><dd>${marketText}</dd></div>`}
      <div><dt>Courier pickup</dt><dd>${courierText}</dd></div>
      <div><dt>Trade hub</dt><dd>${hubText}</dd></div>
    </dl>
    <p class="muted">You choose how to sell from here at the next step.</p>`;
}

// The result's where-to-run section: what it compares, and the button that plans it.
function whereRunHTML(data) {
  const others = (data.options || []).length - 1;
  if (!others) return (data.notes || []).includes('home_scores_best')
    ? `<p class="muted">${esc(data.home_system)} already scores best in your space within ${jumpsText(WIDER_JUMPS)}: no other base to compare.</p>` : '';
  return `<h3 class="where-title">Could another base earn more?</h3>
    <p class="muted">Staying has trade-offs, and so has moving. Plan every answer above for ${others + 1} options side by side: staying at ${esc(data.home_system)}, ${whereList(data)}. Nothing changes unless you pick one.</p>
    <button type="button" class="outline" id="compare-bases">Compare where to run PI</button>
    <div id="bases-result"></div>`;
}

function whereList(data) {
  const names = data.options.slice(1).map(o => o.id === 'best_area' ? `the best-scoring base in your space (${esc(o.system)})`
    : o.id === 'courier' ? `next to the courier pickup (${esc(o.system)})` : `colonies up to ${jumpsText(o.max_jumps)} from home`);
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names[0];
}

function marketsText(o) {
  const c = o.reach.courier, parts = [];
  if (o.reach.trade_hub.at_hub) parts.push(`trade hub ${esc(o.reach.trade_hub.name)}`);
  else if (c) parts.push(c.jumps ? `${esc(c.provider)} pickup ${jumpsText(c.jumps)} away (${esc(c.system)})` : `${esc(c.provider)} picks up here`);
  else parts.push('no courier: haul to Jita / Amarr yourself');
  if (o.reach.home_market.local) parts.push(`${esc(o.reach.home_market.label)} buy orders (estimate)`);
  return parts.join('; ');
}

function fromHomeText(o) {
  if (!o.moves) return o.id === 'wider' ? 'Same home; longer pickup rounds' : 'No move';
  const away = o.jumps_from_home == null ? 'outside the space checked from home' : jumpsText(o.jumps_from_home);
  return `${away}: a move (clones, assets, jump clone)`;
}

function whereAdviceHTML(data, cards) {
  const rec = FLOW.whereToRun(data.options, cards, {hourIsk: iskPerHour()});
  if (!rec) return '';
  const opt = data.options.find(o => o.id === rec.id);
  let text;
  if (rec.id === 'stay' && rec.why === 'best') text = `Stay at ${esc(rec.system)}. None of the other options earns more for the time it takes.`;
  else if (rec.id === 'stay') {
    const other = data.options.find(o => o.id === rec.other);
    text = `Stay at ${esc(rec.system)}. ${esc(WHERE_TITLE[other.id](other))} (${esc(other.system)}) earns only ${signedIsk(rec.delta.isk)} for ${minutesDiff(rec.delta.minutes)}: not enough to pay for moving clones and assets, by the rule of thumb below.`;
  } else if (rec.id === 'wider') text = `Keep ${esc(data.home_system)} and travel up to ${jumpsText(opt.max_jumps)}: about ${signedIsk(rec.delta.isk)} for ${minutesDiff(rec.delta.minutes)}, from colonies further out.`;
  else {
    const because = rec.why === 'courier_stage' ? `the courier picks up there, so there’s no ${rec.stage_jumps}-jump staging trip`
      : rec.why === 'courier' ? 'the courier picks up there' : 'the planets within reach of it score best in your space';
    text = `Moving to ${esc(rec.system)} earns about ${signedIsk(rec.delta.isk)} for ${minutesDiff(rec.delta.minutes)}, mainly because ${because}.`;
  }
  return `<div class="advice where-advice" id="where-advice"><h6>${AC.icon('map-pin')} Recommendation</h6><p>${text}</p>
    <p class="muted">Compared by ISK a week, with extra trips weighed as your goal asks (${goalLabel()}: ${iskPerHour() ? `${iskRound(iskPerHour())} ISK per extra hour of trips` : 'only ISK counts'}). A move is only suggested when it earns at least ${Math.round(FLOW.MOVE_MARGIN * 100)}% more ISK than staying: a rule of thumb, not a calculation. The cost of moving is not counted: hauling your assets, a new jump clone and the trips to get there are up to you to weigh. You decide: nothing changes until you pick an option.</p></div>`;
}

function basesTableHTML(data, cards, done) {
  const stay = cards.stay && !cards.stay.error ? cards.stay : null;
  // A fact that reads the same as staying says so, so the differences stand out instead of repeated access text (#412).
  const stayOption = data.options.find(o => o.id === 'stay');
  const sameAsStay = (o, text) => o.id !== 'stay' && stayOption && text(o) === text(stayOption) ? '<span class="muted">Same as staying</span>' : text(o);
  const values = data.options.map(o => cards[o.id]).filter(c => c && !c.error).map(c => c.totals.isk_per_day);
  const best = values.length && done ? Math.max(...values) : null;
  const items = data.options.map(o => {
    const card = cards[o.id];
    // Against staying (#413): more ISK or less time is favourable (blue), clearly more time is a caution (amber), the rest neutral.
    const tone = (v, f) => f === signedIsk ? (v > 0 ? 'ok' : '') : v >= 5 ? 'warn' : v <= -5 ? 'ok' : '';
    const vsStay = (v, f) => stay && o.id !== 'stay' ? ` <small${tone(v, f) ? ` class="${tone(v, f)}"` : ''}>${f(v)}</small>` : '';
    let figures;
    // The placeholder and an error take the four figure rows, so the facts below stay in line with the other cards.
    if (!card) figures = `<p class="muted where-wait">${done ? 'Not planned' : 'Planning…'}</p>`;
    else if (card.error) figures = `<p class="muted where-wait">${esc(card.error)}</p>`;
    else {
      const f = card.facts || {}, mins = f.minutes_on_trips ?? f.minutes_per_week;
      const stage = f.stage_text ? ` <small>incl. the trips to the courier pickup (${esc(f.stage_text)})</small>`
        : f.stage_jumps ? ` <small>incl. the staging trip to the courier (${jumpsText(f.stage_jumps)})</small>` : '';
      figures = `<dl class="where-figures">
        <div><dt>Income</dt><dd>${isk(card.totals.isk_per_day * 7)} a week${card.stale ? ' <small>older prices, updating</small>' : ''}${best != null && card.totals.isk_per_day === best ? ' <span class="badge">Most ISK</span>' : ''}${vsStay(card.totals.isk_per_day - stay?.totals.isk_per_day, signedIsk)}</dd></div>
        <div><dt>Trips</dt><dd>${hoursText(mins)} a week${stage}${vsStay((mins || 0) - (stay?.facts?.minutes_on_trips ?? stay?.facts?.minutes_per_week ?? 0), minutesDiff)}</dd></div>
        <div><dt>Haul</dt><dd>${m3(card.totals.m3_per_week)} a week</dd></div>
        <div><dt>How sure</dt><dd>${esc(f.uncertainty?.label || '–')}</dd></div>
      </dl>`;
    }
    return `<article class="where-option${o.id === 'stay' ? ' current' : ''}" data-option="${esc(o.id)}">
      <h4>${esc(WHERE_TITLE[o.id](o))}</h4>
      <p class="where-sub">${esc(o.system)} · ${rangeText(o)}</p>
      ${figures}
      <dl class="where-figures where-facts">
        <div><dt>From home</dt><dd>${fromHomeText(o)}</dd></div>
        <div><dt>Markets</dt><dd>${sameAsStay(o, marketsText)}</dd></div>
        <div><dt>Customs offices</dt><dd>${sameAsStay(o, x => esc(x.access.text))}</dd></div>
      </dl>
      ${o.id === 'stay' ? '<p class="where-picked where-current">Your plan now</p>'
        : `<button type="button" class="outline" data-use-option="${esc(o.id)}" ${done ? '' : 'disabled'}>${o.moves ? `Move to ${esc(o.system)}` : 'Use this range'}</button>`}
    </article>`;
  }).join('');
  const notes = [];
  if ((data.notes || []).includes('home_scores_best')) notes.push(`${esc(data.home_system)} already scores best in the space within ${jumpsText(WIDER_JUMPS)}.`);
  if ((data.notes || []).includes('home_is_pickup')) notes.push(`A courier picks up at ${esc(data.home_system)}.`);
  notes.push(`Customs-office tax is assumed at ${num(data.poco_tax_pct)}% where AstraCore can’t read it. Check that you can live and fly there.`);
  return `${done ? whereAdviceHTML(data, cards) : ''}
    <div class="where-options">${items}</div>
    <p class="muted">${notes.join(' ')}</p>`;
}
const WIDER_JUMPS = 6;   // planner/bases.py WIDER_JUMPS

async function loadHomeReach(name) {
  const panel = $('home-reach');
  basesRequest?.abort();
  const my = ++homeReachSeq;
  if (!panel || !name) { if (panel) panel.hidden = true; return; }
  panel.hidden = false;
  panel.innerHTML = `<p class="muted">Checking markets from ${esc(name)}…</p>`;
  let data;
  try {
    const response = await fetch(API + '/home/bases?' + new URLSearchParams({name}), {credentials: 'same-origin'});
    data = await response.json();
    if (!response.ok || data.error) throw new Error(data.error || 'Could not check markets from this home.');
  } catch (error) {
    if (my === homeReachSeq) panel.innerHTML = `<p class="muted">${esc(error.message || 'Could not check markets from this home.')}</p>`;
    return;
  }
  if (my !== homeReachSeq) return;
  panel.innerHTML = homeReachHTML(data);
}

// The result: load the options for the saved home, then plan them on request.
async function loadWhereRun() {
  const panel = $('where-run');
  if (!panel || !st.home_system) return;
  const my = ++homeReachSeq;
  let data;
  try {
    const response = await fetch(API + '/home/bases?' + new URLSearchParams({name: st.home_system}), {credentials: 'same-origin'});
    data = await response.json();
    if (!response.ok || data.error) return;
  } catch (error) { return; }
  if (my !== homeReachSeq || !panel.isConnected) return;
  const html = whereRunHTML(data);
  if (!html) return;
  panel.innerHTML = html;
  panel.hidden = false;
  if ($('compare-bases')) $('compare-bases').onclick = () => compareBases(data, my);
}

// "Move to …" / "Use this range" on the result: saved straight away. A move changes which markets the home reaches,
// so Selling asks again; a wider range from the same home only plans the result again.
async function useBase(option) {
  if (saving) return;
  saving = true;
  saveStatus('Saving…');
  const out = $('bases-result');
  try {
    const response = await fetch(API + '/home?' + new URLSearchParams({name: option.system}), {credentials: 'same-origin'});
    const data = await response.json();
    if (!response.ok || data.error) throw new Error(data.error || 'Could not check that system. Try again.');
    const moved = data.home_system !== saved.home_system;
    const nextAnswered = new Set(answered);
    if (moved) nextAnswered.delete('sell');
    const sell = STEPS.findIndex(s => s.id === 'sell');
    await saveHome(data, {max_jumps: option.max_jumps, max_systems: option.max_systems}, nextAnswered, moved ? sell : RESULT);
    saving = false;
    saveStatus('Saved', {fade: true});
    if (moved) { go(sell); setHint(`Home is now ${data.home_system}. Check how to sell from there, then continue to your plan.`); }
    else go(RESULT);
  } catch (error) {
    saving = false;
    saveStatus('Not saved');
    out?.insertAdjacentHTML('beforeend', `<p class="bad" role="status">${esc(error.message || 'Could not save. Try again.')}</p>`);
  }
}

async function compareBases(data, my) {
  basesRequest?.abort();
  basesRequest = new AbortController();
  const cards = {}, out = $('bases-result'), button = $('compare-bases');
  let ready = false;
  const draw = done => {
    if (my !== homeReachSeq || !out.isConnected) return;
    out.innerHTML = basesTableHTML(data, cards, done);
    out.querySelectorAll('[data-use-option]').forEach(b => b.onclick = () => useBase(data.options.find(o => o.id === b.dataset.useOption)));
  };
  button.disabled = true;
  draw(false);
  const options = data.options.map(o => ({id: o.id, patch: o.patch}));
  const end = await AC.postStream(API + '/whatif', {base: compareBase(), options},
    {signal: basesRequest.signal,
     // "ready": every card is in; stale ones (#452) are sent again with the latest prices before the end.
     onEvent: event => {
       if (event.card) { cards[event.card.id] = event.card; draw(ready); }
       if (event.ready) { ready = true; draw(true); button.disabled = false; }
     }});
  if (my !== homeReachSeq || end.superseded) return;
  draw(true);
  button.disabled = false;
  if (end.error || end.busy) out.insertAdjacentHTML('beforeend', `<p class="muted">${esc(end.error || 'AstraCore is busy. Try again in a moment.')}</p>`);
}

// The answers a question's cards are planned with (#408, FLOW.answersKey). Cards stored for other answers (the
// pilot changed Travel range and came back, say) are dropped before anything is drawn, never shown as current.
function basisOf(step, base = compareBase(step)) {
  return FLOW.answersKey(base, step.options);
}
function dropStaleResults(step, basis = basisOf(step)) {
  if (resultBasis[step.id] === basis) return;
  delete results[step.id];
  complete[step.id] = false;
  resultBasis[step.id] = basis;
}

function showQuestion(step) {
  if (step.id === 'home') { showHome(step); return; }
  $('q').dataset.step = step.id;
  step.options = stepOptions(step);
  if (!routineOnly(step)) dropStaleResults(step);
  const m = step.match(st);
  $('q').innerHTML = `
    <h2 id="question-title" tabindex="-1">${step.q}</h2>
    <p class="intro">${STEP_CONTEXT[step.id]}</p>
    ${routineOnly(step) ? '' : `<p class="muted comparison-context">Estimates use your answers so far. Later choices can change them.${step.id !== 'tier' && step.id !== 'buy' && buyBeforeAnswer() === BUY_ASSUMED ? ` Until you answer Buying, they may buy inputs with up to ${isk(BUY_ASSUMED.input_budget_isk)} ISK tied up.` : ''}</p>`}
    ${ownTripNoteHTML(step)}
    ${marketAccessHTML(step)}
    ${cur <= 1 ? blockedNote() : ''}
    <details class="question-explainer"><summary>How this affects your plan</summary><p>${step.intro}</p></details>
    ${stepHelp(step)}
    <div class="opts" id="opts" role="radiogroup" aria-label="${esc(step.q)}">${step.options.map((o, index) => `
      <div class="opt" data-id="${esc(JSON.stringify(o.id))}" role="radio" tabindex="-1" aria-checked="false"
        aria-labelledby="answer-name-${index}" aria-describedby="answer-blurb-${index}${routineOnly(step) ? '' : ' answer-results-' + index}">
        <div class="badges"></div>
        <div class="ic-wrap">${AC.icon(o.icon, 'lg')}</div><div class="nm" id="answer-name-${index}">${esc(o.label)}</div>
        <div class="bl" id="answer-blurb-${index}">${esc(o.blurb || '')}</div>
        ${routineOnly(step) ? '' : `<div class="res" id="answer-results-${index}"><div class="skel"></div><div class="skel skel-medium"></div></div>`}
      </div>`).join('')}</div>
    ${routineOnly(step) ? '' : '<div class="card-notes" id="card-notes"></div>'}
    ${step.isArea ? areaAdvanced() : ''}
    ${fineTuneHTML(step)}
    ${buybackHTML(step)}
    <div id="advice"></div>
    <div id="compare"></div>
    <div class="nav">
      <button class="outline secondary ${cur === 0 ? 'nav-first' : ''}" id="back" ${cur === 0 ? 'hidden' : ''}>${AC.icon('arrow-left')} <span class="nav-label">Back</span></button>
      <span class="hint" id="navhint"></span>
      <span class="next-reason" id="next-reason"></span>
      <button id="next" aria-describedby="next-reason" aria-disabled="${routineOnly(step) ? 'false' : 'true'}">${nextIndex() === RESULT ? 'Confirm and build' : 'Continue'} ${AC.icon('arrow-right')}</button>
    </div>`;
  const see = $('see-characters');
  if (see) see.onclick = () => { $('characters-panel').open = true; };
  $('back').onclick = () => navigate(backIndex());
  wireFineTune(step);
  wireBuyback(step);
  $('next').onclick = async () => {
    // Not ready: say why (the reason is also shown next to the button), never a silent dead button.
    if ($('next').getAttribute('aria-disabled') === 'true') { setHint($('next-reason').textContent || 'Pick an answer to continue'); return; }
    const target = nextIndex();
    if (await commit(step, target)) go(target);
  };
  document.querySelectorAll('.opt').forEach(el => {
    const pick = () => {
      const id = JSON.parse(el.dataset.id);
      if (saving || el.getAttribute('aria-disabled') === 'true' ||
          (!routineOnly(step) && !(results[step.id] || {})[id])) {
        setHint(saving ? 'Saving your answer. Please wait.' :
          (el.getAttribute('aria-disabled') !== 'true' ? 'Comparing setups. You can pick an answer as soon as it shows its numbers.' :
            'This answer is unavailable. Choose another answer.'));
        return;
      }
      choose(step, id);
    };
    el.onclick = e => { if (!ownControl(el, e?.target)) pick(); };
    el.onkeydown = e => {
      if (ownControl(el, e?.target)) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); }
      if (!['ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
      e.preventDefault();
      const options = [...document.querySelectorAll('.opt')];
      if (!options.length) return;
      const position = options.indexOf(el);
      const index = e.key === 'Home' ? 0 : e.key === 'End' ? options.length - 1 :
        (position + (['ArrowRight', 'ArrowDown'].includes(e.key) ? 1 : -1) + options.length) % options.length;
      options.forEach(option => option.tabIndex = option === options[index] ? 0 : -1);
      const id = JSON.parse(options[index].dataset.id);
      if (!saving && options[index].getAttribute('aria-disabled') !== 'true' &&
          (routineOnly(step) || (results[step.id] || {})[id])) choose(step, id);
      options[index].focus();
    };
  });
  if (step.isArea) wireArea(step);
  // First visit to this question: the suggestion is pre-selected once it's known. Afterwards: the saved answer.
  // A saved answer this drop-off no longer offers (Sell at home only, without a home market) isn't pre-selected:
  // the suggestion is, once the cards are in.
  if (picks[step.id] === undefined && (answered.has(step.id) || routineOnly(step)) && m != null &&
      optOf(step, m)) picks[step.id] = m;
  paint(step);
  setHint(step.isGoal ? 'Your routine comes first. No commitment yet.' : 'Comparing setups with your characters…');
  if (!routineOnly(step) && !step.isArea) load(step);
  else if (step.id === 'cycle') setHint('Choose your routine now. Income comparisons follow once you choose an area.');
  else if (!step.isArea) prefetchNext(step);
}

async function load(step) {
  if (routineOnly(step)) { paint(step); return; }
  if (!st.selected_constellations?.length) { setHint('Find an operating area to compare these choices.'); return; }
  const my = ++seq;
  comparisonRequest?.abort();
  comparisonRequest = new AbortController();
  const base = compareBase(step);
  const basis = basisOf(step, base);
  // Cards planned with these same answers stay on screen while they are planned again (Retry, a re-visit); cards
  // for other answers are dropped, so no card shows figures from a previous setup (#408).
  dropStaleResults(step, basis);
  results[step.id] ||= {};
  complete[step.id] = false;
  comparisonFailed[step.id] = false;
  paint(step);
  // Each card is drawn as soon as its plan is ready; the suggestion and advice wait for all of them. Cards planned
  // before the last market refresh come first, marked stale; {"ready": true} says every card is in, and each stale
  // one is sent again once it is planned with the new prices (#452).
  const cards = {};
  let settled = false;
  const end = await AC.postStream(API + '/whatif', {base, basis, options: step.options.map(o => ({id: o.id, patch: o.patch}))},
    {signal: comparisonRequest.signal,
     onBusy: () => { if (my === seq) setHint('AstraCore is busy, your plan is queued…'); },
     onEvent: event => {
       if (my !== seq) return;
       if (event.queue && !settled) setHint(queueText(event.queue));
       if (event.area_progress && !settled) setHint(`Comparing nearby areas: ${event.area_progress.completed} of ${event.area_progress.total} for this answer…`);
       if (event.card && FLOW.cardMatches(event.card, basis) && resultBasis[step.id] === basis) {
         cards[event.card.id] = event.card;
         (results[step.id] ||= {})[event.card.id] = event.card;
         paint(step);
       }
       if (event.ready && !settled) {
         settled = true;
         settleComparison(step, base, cards, {});
       }
     }});
  if (my !== seq || end.superseded) return;            // user moved on
  if (settled) { paint(step); return; }                // answered at "ready"; the refreshed cards are painted
  settleComparison(step, base, cards, end);
}

// Every card of the comparison is in (the stream's end, or "ready" when stale cards are planned again after it).
function settleComparison(step, base, cards, end) {
  const rows = step.options.map(o => cards[o.id]).filter(Boolean);
  if (end.error || rows.length < step.options.length) {
    setHint(end.error || 'Could not compare these setups.');
    comparisonFailed[step.id] = true;   // paint() shows Retry, and says which cards have no estimate yet
    paint(step);
    return;
  }
  const coverage = rows.find(r => r.selling_coverage)?.selling_coverage;
  if (!st.auto_area && coverage && JSON.stringify(coverage) !== JSON.stringify(SELL_COVERAGE)) {
    SELL_COVERAGE = coverage;
    // A route that became reachable (or not) changes what the cards assume: plan them again.
    if (step.id === 'sell' || needsOwnTrip() !== !!$('own-trip-note') ||
        !!compareBase(step).use_sell_orders !== !!base.use_sell_orders) { showQuestion(step); return; }
    if ($('market-access')) $('market-access').outerHTML = marketAccessHTML(step);
  }
  results[step.id] = Object.fromEntries(rows.map(x => [x.id, x]));
  complete[step.id] = true;
  if (picks[step.id] === undefined) choose(step, recommend(step) ?? step.match(st));
  else {   // keep the requested limits even when the displayed current plan uses less
    const answer = answerOf(step, picks[step.id]);
    if (answer) Object.assign(st, answer.patch);
    paint(step);
  }
  const kept = results[step.id][picks[step.id]];
  setHint(kept && kept.error
    ? 'Your earlier answer no longer works with your other choices. Pick another to continue.'
    : 'Click an answer to compare. You can come back and change it later.');
  if (kept && !kept.error) prefetchNext(step);
  if (step.isArea && PLANNABLE > 0 && st.auto_area && !st.use_self_haul &&
      rows.every(row => row.error) && rows.some(row => row.error_steps?.includes('sell'))) {
    $('advice').innerHTML += `<div class="flash warn"><div><strong>Try a selling method before choosing your area.</strong>
      <p>These previews could not build a productive plan with your current selling choices. You can try hauling to Jita or Amarr yourself. Journey time, fuel and loss risk are not priced. Continue keeps this choice for the next previews; confirm or change it at Selling.</p>
      <button type="button" class="outline" id="preview-area-self-haul">Preview with my own hauling</button></div></div>`;
    $('preview-area-self-haul').onclick = () => {
      Object.assign(st, SELL.self, {area_self_haul_preview: true});
      delete picks[step.id];
      load(step);
    };
  }
}

// The same answers as a table: income, your time, effort and uncertainty in one place.
function compareHTML(step, rec, pick) {
  const res = results[step.id]; if (!res) return '';
  const sell = step.metric === 'sell';
  const rows = step.options.filter(o => res[o.id] && !res[o.id].error).map(o => ({
    label: o.label, totals: res[o.id].totals, facts: res[o.id].facts, current: o.id === pick,
    note: [o.id === pick ? (o.id === rec ? 'Your pick · suggested' : 'Your pick') : (o.id === rec ? 'Suggested' : ''),
           res[o.id].same_as != null && optOf(step, res[o.id].same_as) ? `same plan as ${optOf(step, res[o.id].same_as).label}` : '',
           res[o.id].stale ? 'older prices' : '']
      .filter(Boolean).join(' · '),
    income: value(step, res[o.id]), incomeNote: res[o.id].home_sale_unverified ? 'regional estimate' : sell ? 'paid out' : '',
  }));
  if (rows.length < 2) return '';
  return `<details class="compare-box" id="compare-details" ${compareOpen ? 'open' : ''}>
    <summary>Compare answers side by side: income, your time and uncertainty</summary>
    ${AC.compareTableHTML({caption: `${step.title}: what each answer means for your plan`, rows, first: 'Answer'})}
    <p class="muted compare-note">Income is after taxes, hauling and fees. Your time is a rough estimate, the same for every answer.
      Uncertainty lists what can make real income differ from the estimate, scored by how much of the income
      depends on sell orders, courier transit or held batches; it is not a probability. Reasons every answer
      shares are greyed.</p>
    <p class="help-line">${AC.helpFor(HELP.time, {glossary: GLOSSARY, showLabel: true})}</p></details>`;
}

function choose(step, id) {
  if (id === null || id === undefined || !optOf(step, id)) return;
  const shown = extrasOf(step).map(x => x.id).join();
  picks[step.id] = id;
  Object.assign(st, answerOf(step, id).patch);
  paint(step);
  if (extrasOf(step).map(x => x.id).join() !== shown && $('fine-tune')) {   // e.g. Ship appears with your own trip
    $('fine-tune').outerHTML = fineTuneHTML(step);
    wireFineTune(step);
  }
  prefetchNext(step);
}

// Why Continue can't go on yet ('' = it can): shown next to the button, read out with it.
function nextReason(step) {
  const pick = picks[step.id], r = pick != null ? (results[step.id] || {})[pick] : null;
  return FLOW.continueReason({saving, routine: routineOnly(step), isArea: !!step.isArea,
    hasArea: !!st.home_system && !!st.selected_constellations?.length, comparing: !complete[step.id], pick: pick ?? null,
    pickReady: !!(r && !r.error), pickError: !!r?.error});
}
function setNext(reason) {
  if (!$('next')) return;
  $('next').setAttribute('aria-disabled', reason ? 'true' : 'false');
  $('next-reason').textContent = reason;
  if ($('back')) $('back').setAttribute('aria-disabled', String(saving));
}

function paint(step) {
  const res = results[step.id] || {};
  const done = routineOnly(step) || !!complete[step.id];   // every card is in: suggest and advise
  const rec = done ? recommend(step) : null;
  const pick = picks[step.id];
  setNext(nextReason(step));
  $('opts').setAttribute('aria-busy', String(!done));
  const vals = step.options.map(o => value(step, res[o.id])).filter(v => v != null);
  const top = Math.max(1, ...vals);
  // Every card's figures first: their rows line up across the cards (the longest list of key figures sets how many
  // rows every card has), and a note that several cards would repeat word for word is said once, below the cards.
  const cards = new Map();
  if (!routineOnly(step)) for (const o of step.options) {
    const r = res[o.id];
    if (r && !r.error) cards.set(o.id, cardFigures(step, o, r, res, rec));
  }
  const shared = sharedNotes(step, cards, done);
  setCardRows(Math.max(2, ...[...cards.values()].map(c => c.primary.length)));
  if ($('card-notes')) $('card-notes').innerHTML = shared.html;
  document.querySelectorAll('.opt').forEach(el => {
    const id = JSON.parse(el.dataset.id), r = res[id], o = optOf(step, id);
    el.classList.toggle('pick', id === pick);
    el.classList.toggle('recd', id === rec && id === pick);
    el.setAttribute('aria-checked', id === pick ? 'true' : 'false');
    el.setAttribute('aria-disabled', String(saving || !!r?.error));
    el.tabIndex = id === pick || (pick == null && el === $('opts').firstElementChild) ? 0 : -1;
    el.classList.toggle('err', !!r?.error);
    // Each label means one thing (#413): "Your pick" marks the selection, "Suggested" the suggestion, on whichever card.
    el.querySelector('.badges').innerHTML = (id === pick && !step.isGoal ? `<span class="badge mine">${AC.icon('check')}<span class="badge-t">Your pick</span></span>` : '') +
      (rec != null && id === rec ? `<span class="badge rec">${AC.icon('lightbulb')}<span class="badge-t">Suggested</span></span>` : '');
    if (routineOnly(step)) return;
    if (!r) { pendingFigures(el, !!comparisonFailed[step.id]); return; }
    if (r.error) { el.classList.add('err'); const box = el.querySelector('.res'); box.innerHTML = `<div class="bad answer-error">${esc(r.error)}</div>`; pendingKind.delete(box); return; }
    const {v, primary, rows, iskHelp, timeHelp, notes} = cards.get(id);
    const detailsKey = JSON.stringify([step.id, id]);
    const parts = {
      figures: `<div class="isk"><span class="isk-v">${isk(v * 7)}</span><span class="isk-u"><small>${[
          'ISK/week', step.metric === 'sell' && !r.home_sale_unverified ? 'paid out' : '', r.stale ? 'older prices' : '']
          .filter(Boolean).join(' · ')}</small>${iskHelp.button}</span></div>
        <div class="bar"><i></i></div>
        ${metricsHTML(primary)}`,
      more: `${metricsHTML(rows)}
        <div class="mix">${step.id === 'tier' ? '' : esc(r.mix)}${step.id === 'sell' && r.channels.length ? '<br>' + r.channels.map(esc).join(' · ') : ''}</div>`,
      notes: iskHelp.answer + timeHelp.answer + notes.filter(n => !shared.ids.has(n)).join(''),
    };
    paintAnswerFigures(el, detailsKey, o, parts);
    const barWidth = Math.max(3, v / top * 100);
    el.querySelector('.bar i').style.width = `${Number.isFinite(barWidth) ? barWidth : 3}%`;
  });
  // Retry stays until a comparison succeeds: a click on a card, the hour control or a streamed card repaints
  // the advice, and must not take the button away. Picks and open details are kept through the retry.
  $('advice').innerHTML = routineOnly(step) ? '' : (comparisonFailed[step.id] ? RETRY_HTML : '') + staleNoteHTML(step, res) + advice(step, rec, pick);
  const retry = comparisonFailed[step.id] && $('retry-comparison');
  if (retry) retry.onclick = () => load(step);
  $('compare').innerHTML = routineOnly(step) || !done ? '' : compareHTML(step, rec, pick);
  $('compare-details')?.addEventListener('toggle', e => { compareOpen = e.target.open; });
}

// A card's time figure in the short form (6h 50m) so it fits next to its label in a four-card row.
const shortDuration = m => duration(m).replace(/ h /, 'h ').replace(/ min$/, 'm');
// One card's figures and notes (paint() lays them out): key figures, the rest for "More figures", and its notes.
function cardFigures(step, o, r, res, rec) {
  const v = value(step, r), t = r.totals;
  // The card's "?" buttons sit next to their figures; their answers open below the figures, at full card width.
  const iskHelp = AC.helpPartsFor(HELP.isk, {glossary: GLOSSARY}), timeHelp = AC.helpPartsFor(HELP.time, {glossary: GLOSSARY});
  // Short labels; whether the trip is in the time is said once, in the card's note below the figures.
  // One period for every figure on the card (#454): income per week, like your time, hauling, restarts and logins.
  const primary = [
    ['clock', r.self_haul && !r.self_haul_trip ? 'Upkeep trips / week' : 'Trips / week', '≈' + shortDuration(tripMinutes(o, r)), timeHelp.button],
  ];
  const rows = [
    ['truck', 'Haul / week', m3(t.m3_per_week)],
    ['refresh-cw', 'Restarts / week', count(t.restarts_per_week)],
    ['map', 'Systems', t.systems],
    ['factory', 'Factory planets', t.factories],
  ];
  if (step.logins) primary.push(['key-round', 'Logins / week', count(7 / o.patch.cycle_days)]);
  else if (step.metric === 'sell') primary.push(['coins', 'Per batch', isk(r.sell_net_per_cycle)]);
  else if (step.metric === 'buy') primary.push(['wallet', 'ISK tied up', t.capital_isk ? isk(t.capital_isk) : 'none']);
  // Products: what each answer's plan makes and buys is what sets the cards apart (an "Up to P3" plan can be P2
  // factories on bought P1), so both are on the card's face, not under More figures.
  else if (step.id === 'tier') primary.push(['factory', 'Makes', r.mix ? esc(r.mix) : 'nothing'],
    ['wallet', 'Inputs bought / week', t.buy_isk_per_day ? isk(t.buy_isk_per_day * 7) : 'none']);
  else primary.push(rows.shift());
  if (r.self_haul_trip) (step.id === 'sell' || step.id === 'buy' ? primary : rows).push(tripRow(r.self_haul_trip),
    ...[hubRow(r.self_haul_trip), fuelRow(r.self_haul_trip)].filter(Boolean));
  else if (r.courier_haul) (step.id === 'sell' || step.id === 'buy' ? primary : rows).push(courierRow(r.courier_haul),
    ...[stageRow(r.stage_trip)].filter(Boolean));
  // ISK for each hour of trips, the yardstick of ratting and of the goal (#497). Not when the time leaves out the trip.
  const perHour = r.self_haul && !r.self_haul_trip ? null : AC.hourlyIsk(v * 7, tripMinutes(o, r));
  const logins = loginMinutes(r);
  if (logins != null) rows.unshift(['key-round', 'In your logins / week', '≈' + shortDuration(logins)]);
  if (perHour != null) rows.unshift(['timer', 'ISK / hour of trips', '≈' + isk(perHour)]);
  if (t.transfers) rows.push(['handshake', 'Transfers', t.transfers]);
  if (t.buy_isk_per_day && step.id !== 'tier') rows.push(['wallet', 'Inputs bought / week', isk(t.buy_isk_per_day * 7)]);
  if (r.holds) rows.push(['pause', 'Batches held back', r.holds]);
  if (r.unpaid_batches) rows.push(['circle-x', 'No courier pays', r.unpaid_batches]);   // #473: not counted as income
  const notes = [tripWarningHTML(r.self_haul_trip || r.courier_haul),
    emptyPlan(r) ? emptyPlanNoteHTML(o) : r.home_sale_unverified || r.self_haul ? exclusionNoteHTML(step, o, r, res, rec) : noTripNoteHTML(o, r),
    r.same_as != null ? sameAsHTML(step, r) + (step.id === 'tier' ? tierReasonHTML(r.own_tier_need) : '') : step.id === 'tier' ? samePlanHTML(step, o, r, res) : '',
    step.id === 'tier' ? teamworkNoteHTML(r) : ''].map(n => n.trim()).filter(Boolean);
  return {v, primary, rows, iskHelp, timeHelp, notes};
}
// A note that two or more cards would show word for word is said once, under the cards, naming the answers it
// is about ("say it once"). A "Not suggested" reason every card shares says that no answer is suggested here.
function sharedNotes(step, cards, done) {
  const seen = new Map();
  cards.forEach((c, id) => c.notes.forEach(n => seen.set(n, [...(seen.get(n) || []), id])));
  const ids = new Set(), html = [];
  seen.forEach((owners, note) => {
    if (owners.length < 2) return;
    ids.add(note);
    const every = done && owners.length === cards.size;
    const names = owners.map(id => esc(optOf(step, id)?.label || '')).join(', ');
    html.push(/Not suggested: /.test(note)
      ? note.replace(/Not suggested: (it )?/, (_, it) => every ? `No answer is suggested here: ${it ? 'each one ' : ''}` : `Not suggested for ${names}: ${it || ''}`)
      : `<div class="card-note-for">${every ? 'Every answer' : names}:</div>${note}`);
  });
  return {ids, html: html.join('')};
}
// How many rows of key figures every card in the question has (they share the rows, so each figure lines up).
function setCardRows(n) {
  const style = $('opts')?.style;
  if (!style?.setProperty) return;
  style.setProperty('--figure-rows', String(n));
  style.setProperty('--fig-rows', String(n + 2));      // the ISK line, its bar, the key figures
  style.setProperty('--res-rows', String(n + 4));      // ... then "More figures" and the notes
  style.setProperty('--card-rows', String(n + 7));     // ... under the icon, name and blurb
}

// A card's figures are repainted on every streamed card and same_as re-send. Once the card has figures, only the
// parts whose HTML changed are replaced: the "More figures and production" toggle stays the same element, so a click
// that lands during a repaint still opens it (#381).
const paintedHTML = new WeakMap();
// Cards planned with order books from before the last refresh say so, once for the question (#452).
function staleNoteHTML(step, res) {
  const stale = step.options.map(o => res[o.id]).filter(r => r && r.stale);
  if (!stale.length) return '';
  const at = Math.min(...stale.map(r => r.priced_at || Infinity));
  const when = Number.isFinite(at) ? ` from ${AC.ago(at)}` : ' from before the latest refresh';
  return `<p class="muted text-small stale-note" role="status">Cards marked “older prices” use order books${when}. ${stale.some(r => r.refreshing)
    ? 'They are being planned again with the latest prices and update by themselves.'
    : 'Newer prices came in after they were planned. Continue plans your choice with the latest prices.'}</p>`;
}
const comparisonFailed = {};   // step id -> its last comparison ended without every card (#408)
const RETRY_HTML = '<div class="flash warn"><span>Comparison unavailable. Your saved answers are safe.</span><button class="outline" id="retry-comparison">Retry comparison</button></div>';
// A card with no figures for the answers on screen (yet): placeholders while it is planned, a plain note once the
// comparison failed. Never the previous setup's figures (#408).
const pendingKind = new WeakMap();
function pendingFigures(el, failed) {
  const box = el.querySelector('.res'), kind = failed ? 'failed' : 'waiting';
  if (!box || pendingKind.get(box) === kind) return;
  box.innerHTML = failed
    ? '<p class="muted answer-pending">No estimate for your current answers yet. Retry the comparison below.</p>'
    : '<div class="skel"></div><div class="skel skel-medium"></div>';
  pendingKind.set(box, kind);
}
function setPart(node, html) {
  if (!node || paintedHTML.get(node) === html) return;
  node.innerHTML = html;
  paintedHTML.set(node, html);
}
function paintAnswerFigures(el, detailsKey, o, parts) {
  const res = el.querySelector('.res');
  const details = el.querySelector('.answer-details');
  if (details && details.dataset.key === detailsKey) {
    setPart(el.querySelector('.answer-figures'), parts.figures);
    setPart(el.querySelector('.answer-more'), parts.more);
    setPart(el.querySelector('.answer-notes'), parts.notes);
    return;
  }
  pendingKind.delete(res);
  const focusedSummary = el.querySelector('.answer-details > summary');
  const restoreDetailsFocus = focusedSummary && focusedSummary === document.activeElement;
  res.innerHTML = `
    <div class="answer-figures">${parts.figures}</div>
    <details class="answer-details" data-key="${esc(detailsKey)}" ${answerDetailsOpen.has(detailsKey) ? 'open' : ''}>
      <summary>More figures and production <span class="sr-only">for ${esc(o.label)}</span></summary>
      <div class="answer-more">${parts.more}</div>
    </details>
    <div class="answer-notes">${parts.notes}</div>`;
  paintedHTML.set(el.querySelector('.answer-figures'), parts.figures);
  paintedHTML.set(el.querySelector('.answer-more'), parts.more);
  paintedHTML.set(el.querySelector('.answer-notes'), parts.notes);
  const fresh = el.querySelector('.answer-details');
  fresh.addEventListener('toggle', () => {
    if (fresh.open) answerDetailsOpen.add(detailsKey);
    else answerDetailsOpen.delete(detailsKey);
  });
  if (restoreDetailsFocus) fresh.querySelector('summary').focus({preventScroll: true});
}

// An answer the suggestion leaves out says why on its own card (#409), and when it earns more after the value of
// your time than the suggestion, says that too: the higher figure is real, it just rests on what can't be checked.
function exclusionReasonOf(step, o, r, res, rec) {
  const suggested = rec != null && rec !== o.id && res[rec] && !res[rec].error ? optOf(step, rec) : null;
  const higher = suggested && net(step, o, r) > net(step, suggested, res[rec]) + 1 ? suggested.label : '';
  return FLOW.exclusionReason(r, {homeMarket: HOME_MARKET, higherThan: higher});
}
function exclusionNoteHTML(step, o, r, res, rec) {
  const why = exclusionReasonOf(step, o, r, res, rec);
  return why ? `<p class="help-line not-suggested" data-reasons="${esc(why.keys.join(' '))}">${AC.icon('info')} ${esc(why.text)}</p>` : '';
}

// Own trip figures on an answer card (planner/haul.py): cargo per trip, how far the hub is (#389), and a warning
// when the trip needs several freighter loads or the plan mostly resells bought inputs.
// A figure with several parts wraps between them only, never inside a number and its unit (#411).
const figureParts = (...parts) => parts.filter(Boolean).map((p, i, all) => `<span class="nw">${p}${i < all.length - 1 ? ' ·' : ''}</span>`).join(' ');
// One figure per row: icon, label and "?" on the left, the figure on the right. A row that doesn't fit wraps the
// figure onto its own line (right-aligned) instead of squeezing the label, so nothing can leave the card.
const metricsHTML = rows => `<div class="metrics">${rows.map(([icon, label, value, help = '']) =>
  `<div class="metric"><span class="metric-k">${AC.icon(icon)}<span class="metric-t">${label}</span>${help}</span>` +
  `<span class="metric-v">${value}</span></div>`).join('')}</div>`;
// A batch that sells at one hub and buys at the other is a trip to each (#432): each hub is named with its own
// cargo and distance, and "loads" only counts one hub's cargo past a load.
const hubCargo = h => Math.max(+h.out_m3 || 0, +h.in_m3 || 0);
const tripHubs = trip => (trip.hubs || []).filter(h => hubCargo(h) > 0);
function tripRow(trip) {
  const hubs = tripHubs(trip);
  if (hubs.length > 1) return ['truck', 'Haul / trip', figureParts(...hubs.map(h =>
    `${esc(h.hub)} ${m3(hubCargo(h))}${h.trips > 1 ? ` (${h.trips} loads)` : ''}`))];
  return ['truck', 'Haul / trip', figureParts(m3(trip.trip_m3), trip.trips > 1 && `${trip.trips} loads`)];
}
// One hub's distance: gates, or a jump freighter's cyno jumps and gates (#427); a labelled estimate while unknown.
function hubRoute(trip, h, sep = ' ') {
  if (trip.ship === 'jump' && h.cyno_jumps && !h.gates_only)
    return `${h.cyno_jumps} cyno + ${h.gate_jumps} gates${h.estimated ? `${sep}(estimate)` : ''}`;
  return h.jumps == null ? `≈ ${h.minutes_per_trip} min${sep}(estimate)` : `${h.jumps} jumps`;
}
// The hub (or each hub) and its distance. None for plans saved before the distance was known.
function hubRow(trip) {
  if (!trip.hub) return null;
  const hubs = tripHubs(trip);
  if (hubs.length > 1) return ['map-pin', 'Trips to hubs', figureParts(...hubs.map(h => `${esc(h.hub)} ${hubRoute(trip, h)}`))];
  const h = {minutes_per_trip: trip.minutes_per_trip, ...((trip.hubs || []).find(x => x.hub === trip.hub) || {}), jumps: trip.jumps};
  return ['map-pin', 'Trip to hub', figureParts(esc(trip.hub), hubRoute(trip, h, '</span> <span class="nw">'))];
}
// A jump freighter's isotopes per week, when they are charged (#427).
function fuelRow(trip) {
  if (trip.ship !== 'jump' || !trip.fuel_charged || !trip.fuel_isk_per_day) return null;
  return ['coins', 'Isotopes / week', figureParts(`≈ ${isk(trip.fuel_isk_per_day * 7)}`, '<small>taken off</small>')];
}
// Courier legs (#390): the fullest leg per batch, and how many contracts the batch needs on all legs. The warning
// below counts one leg's contracts, so each number says which it covers (#411).
function courierRow(c) {
  return ['truck', 'Courier / batch', figureParts(m3(c.trip_m3),
    c.contracts > c.legs.length && `${c.contracts} contracts${c.legs.length > 1 ? '</span> <span class="nw">on all legs' : ''}`)];
}
// The round trips to a courier pickup a few jumps from the drop-off (#475): haul.stage, in the self-haul ship's loads.
function stageRow(st) {
  if (!st || !st.trips_per_week) return null;
  return ['map-pin', 'To the pickup', figureParts(`≈ ${num(st.trips_per_week, Number.isInteger(st.trips_per_week) ? 0 : 1)} trip${st.trips_per_week === 1 ? '' : 's'} / week`,
    `<small>${esc(st.jumps)} jumps to ${esc(st.pickup)} · ${esc(st.ship)}</small>`)];
}
function tripWarningHTML(trip) {
  if (!trip) return '';
  const out = [];
  if (trip.over_capacity && trip.legs) out.push(...trip.legs.filter(l => l.contracts > 1).map(l =>
    `${l.from} → ${l.to}: about ${m3(l.m3)} every ${num(trip.every_days)} days, at most ${m3(l.max_m3)} per contract (${l.contracts} contracts on this leg).`));
  else if (trip.over_capacity) {
    const full = tripHubs(trip).filter(h => h.trips > 1), ship = trip.ship === 'jump' ? 'jump freighter' : 'freighter';
    out.push(full.length ? full.map(h => `${h.hub}: about ${m3(hubCargo(h))} every ${num(trip.every_days)} days, ${h.trips} ${ship} loads.`).join(' ')
      : `About ${m3(trip.trip_m3)} per trip: ${trip.trips} freighter loads every ${num(trip.every_days)} days.`);
  }
  if (trip.inputs_dominate) out.push(`Bought inputs cost ${Math.round(100 * Math.min(trip.bought_share, 9.99))}% of what the products sell for: mostly resold goods, not your own PI.`);
  return out.length ? `<div class="trip-warn">${AC.icon('triangle-alert')} ${out.map(esc).join(' ')}</div>` : '';
}

// An own-trip answer whose plan makes no trip: a whole trip (time and isotopes) costs more than its cargo earns.
function noTripNoteHTML(o, r) {
  if (!(o && o.patch && o.patch.use_self_haul) || r.self_haul || r.self_haul_trip) return '';
  return `<p class="help-line not-suggested" data-reasons="no_trip">${AC.icon('info')} Not suggested: one trip to the hub costs more (its time and any isotopes) than this cargo earns there, so this plan makes none. Bigger batches (Batches, under Fine-tune) spread each trip over more cargo.</p>`;
}
// An answer whose plan places no colony at all: at this hour value nothing on its route earns the time it takes.
function emptyPlanNoteHTML(o) {
  // #534: an own trip that pays for nothing costs its time and, from low- or null-sec, a jump freighter's isotopes (cash)
  const text = o && o.patch && o.patch.use_self_haul
    ? 'Plans nothing: your own trip to Jita or Amarr costs more than a batch earns (from low- or null-sec, a jump freighter’s isotopes and time). Bigger batches (Batches, under Fine-tune) spread each trip over more cargo; a courier is usually cheaper.'
    : iskPerHour() > 0
    ? `Plans nothing: no colony on this route earns enough for the trips it adds (visits, pickups, restocks, hauling) at ${goalLabel()}, which asks ${iskRound(iskPerHour())} ISK per extra hour of trips. Maximum ISK at Goal takes any income.`
    : 'Plans nothing: no colony on this route earns anything after its costs.';
  return `<p class="help-line not-suggested" data-reasons="empty_plan">${AC.icon('info')} ${esc(text)}</p>`;
}
// Products step: a card planned with Teamwork turned on for its tier says so, when its plan uses it.
function teamworkNoteHTML(r) {
  if (!r.teamwork_auto || !r.totals.transfers) return '';
  return `<div class="same-plan">Your characters supply each other here (${r.totals.transfers} transfer${r.totals.transfers === 1 ? '' : 's'}): turned on because your plan has factories. Change it at Buying, under Fine-tune.</div>`;
}
// A contained plan can be the best current result while the wider requested answer stays allowed.
function sameAsHTML(step, r) {
  const same = optOf(step, r.same_as);
  if (same && step.isGoal) return `<div class="same-plan">Same plan as ${esc(same.label)}: it earns more here, so more trips add nothing that pays.</div>`;
  return same ? `<div class="same-plan">Same plan as ${esc(same.label)}, which earns more here. Your ${esc(optOf(step, r.id)?.label || 'selected limits')} choice stays allowed.</div>` : '';
}
// Products step: a card whose plan stops below the tier it allows says so, and why ("Same plan as Up to P2").
// #555: why a card's own plan stopped below its tier, in plain words (AC.tierReason).
const tierReasonHTML = need => { const why = need && AC.tierReason ? AC.tierReason(need) : ''; return why ? `<p class="tier-reason">${esc(why)}</p>` : ''; };
function samePlanHTML(step, o, r, res) {
  const need = r.tier_need;
  if (!need || need.allowed !== o.patch.max_tier) return '';
  const lower = optOf(step, need.used), lr = lower && res[lower.id];
  const same = !!(lr && !lr.error && lower.id !== o.id && lr.mix === r.mix && AC.aboutSame(value(step, lr), value(step, r)));
  const t = AC.tierHelp(need, {same, sameLabel: lower ? lower.label : ''});
  const why = AC.tierReason ? AC.tierReason(need) : '';   // #555: the reason itself, not only behind the "?"
  return t ? `<div class="same-plan">${esc(t.short)}${AC.helpHTML({text: t.text, label: t.question, more: GLOSSARY + '#higher-tiers'})}${why ? `<p class="tier-reason">${esc(why)}</p>` : ''}</div>` : '';
}

function advice(step, rec, pick) {
  const res = results[step.id]; if (!res) return '';
  const limit = cannotChangeHTML(step, res);
  if (limit) return limit;
  // An answer resting on an unverified home market or your own trip already says why on its card (or once under
  // the cards when they all share it): no advice box repeats it.
  if ((pick != null && (res[pick]?.home_sale_unverified || res[pick]?.self_haul)) ||
      (rec == null && byEffort(step, res).some(o => res[o.id].home_sale_unverified || res[o.id].self_haul))) return '';
  if (rec == null) return '';
  const ok = recommendationOptions(step, res);
  if (ok.length > 1 && ok.slice(1).every(o => !diffs(step, ok[0], o).matters))
    return `<div class="advice"><p>These answers make no real difference for your characters. Pick whichever you like.</p></div>`;
  const r = optOf(step, rec);
  // What the extra ISK pays per extra hour of work, against what your goal asks for it (#464): a figure a pilot can
  // hold against their own ratting rate.
  const goalAsks = iskPerHour() ? `${goalLabel()} asks ${iskRound(iskPerHour())} ISK per extra hour of trips` : 'Maximum ISK counts income only';
  const rate = (isk7, minutes) => minutes >= 5 ? ` (about ${iskRound(isk7 / (minutes / 60))} ISK per extra hour of trips)` : '';
  const p = [];
  if (pick != null && pick !== rec && res[pick] && !res[pick].error) {
    const d = diffs(step, optOf(step, pick), r);
    if (!d.matters) return '';
    p.push(`We'd suggest <b>${esc(r.label)}</b>: ${sentence(d)}.`);
  } else {
    const easier = ok.slice(0, ok.indexOf(r)).reverse().find(o => diffs(step, o, r).matters);
    const best = ok.reduce((a, o) => value(step, res[o.id]) > value(step, res[a.id]) ? o : a, ok[0]);
    if (easier) {
      const d = diffs(step, easier, r), dm = tripMinutes(r, res[rec]) - tripMinutes(easier, res[easier.id]);
      p.push(`Compared to <b>${esc(easier.label)}</b>, <b>${esc(r.label)}</b> means ${sentence(d)}${rate(d.isk * 7, dm)}. ${goalAsks}, so that's worth it.`);
    }
    const skipped = byEffort(step, res).filter(o => !ok.includes(o) && !emptyPlan(res[o.id]) && net(step, o, res[o.id]) > net(step, r, res[rec]) + 1)
      .sort((a, b) => net(step, b, res[b.id]) - net(step, a, res[a.id]))[0];
    if (skipped) p.push(`<b>${esc(skipped.label)}</b> shows more ISK but isn't suggested: its card says why.`);
    if (best.id !== rec) {
      const d = diffs(step, r, best);
      if (d.matters) p.push(step.id === 'buy'
        ? `<b>${esc(best.label)}</b> would earn more (${sentence(d)}), but that's within ${Math.round((1 - BUY_ENOUGH) * 100)}% for a smaller stake. Pick it if you're happy to tie up the ISK.`
        : `<b>${esc(best.label)}</b> would earn more (${sentence(d)}${rate(d.isk * 7, tripMinutes(best, res[best.id]) - tripMinutes(r, res[rec]))}), but ${goalAsks}, so the extra effort isn't worth it.`);
    }
    if (!p.length) return '';
  }
  return `<div class="advice"><h6>${AC.icon('lightbulb')} Our advice</h6>${p.map(x => `<p>${x}</p>`).join('')}</div>`;
}

// ---- Area step: constellations + drop-off (advanced) --------------------------------------------
function areaAdvanced() {
  if (st.home_system) return '<p id="area-summary" class="muted"></p>';
  return `<label class="check"><input type="checkbox" id="auto-area" ${st.auto_area ? 'checked' : ''}> Let AstraCore choose</label>
    <p class="muted">Compare up to five nearby areas in the space loaded below, using your answers and estimated upkeep. Check that you can use the space; sovereignty alone does not grant access.</p>
    <p id="area-summary" class="muted">Checking the area suggested by your colonies and alliance…</p>
    <div class="area-start" id="guided-area-start" ${st.selected_constellations?.length ? 'hidden' : ''}>
      <h3>Where do you want to do PI?</h3>
      <p>No colonies or sovereignty to start from? Find the region, constellation or system where you fly.</p>
      <label>Region, constellation or system<input id="area-search" value="${esc(st.extra_area || '')}" placeholder="e.g. The Forge"></label>
      <button type="button" id="find-area">Find planets</button></div>
    <details class="area-adv box" id="area-adv"><summary>Fine-tune: constellations and drop-off</summary>
    <div id="area-body"><div class="skel"></div></div></details>`;
}
async function wireArea(step) {
  if (st.home_system) {
    $('area-summary').textContent = `Home and drop-off: ${st.home_system}. Compare colony locations within your chosen gate-jump range. Check access and POCO taxes in game; nearby space is not automatically usable.`;
    load(step);
    return;
  }
  const det = $('area-adv');
  let areaSeq = 0;
  const loadArea = async (search = null, replaceSelection = false, preserveSelection = false) => {
    const visit = ++areaSeq;
    det.dataset.loaded = '1';
    let a;
    try {
      const query = new URLSearchParams({hub_system: st.hub_system || ''});
      if (search !== null) query.set('extra_area', search);
      if (!replaceSelection && (preserveSelection || st.selected_constellations?.length))
        query.set('selected_constellations', (st.selected_constellations || []).join(','));
      const response = await fetch(API + '/area?' + query, {credentials: 'same-origin'});
      if (!response.ok) throw new Error('Could not load the area');
      a = await response.json();
    } catch (error) {
      if (!det.isConnected || visit !== areaSeq) return;
      det.open = true;
      delete det.dataset.loaded;
      $('area-body').innerHTML = '<div class="flash warn"><span>Could not load your area. Check your connection and retry.</span><button class="outline" id="retry-area">Retry area</button></div>';
      $('retry-area').onclick = () => loadArea(search, replaceSelection);
      return;
    }
    if (!det.isConnected || visit !== areaSeq) return;
    if (replaceSelection || (!preserveSelection && !st.selected_constellations?.length)) st.selected_constellations =
      replaceSelection && a.added_constellations?.length ? a.added_constellations : a.selected || [];
    SELL_COVERAGE = a.selling_coverage;
    if (needsOwnTrip() !== !!$('own-trip-note')) { showQuestion(step); return; }
    $('guided-area-start').hidden = !!st.selected_constellations.length;
    const manualSummary = `Suggested area: ${st.selected_constellations.length} constellation${st.selected_constellations.length === 1 ? '' : 's'}. Continue confirms this area and your travel choice.`;
    $('area-summary').textContent = !st.selected_constellations.length
      ? 'No planets found yet. Search for your operating region below.'
      : st.auto_area ? 'AstraCore will compare nearby areas across your loaded space. Continue confirms this and your travel choice.' : manualSummary;
    const sel = new Set((st.selected_constellations && st.selected_constellations.length ? st.selected_constellations : a.selected).map(Number));
    const matches = (a.matches || []).map(match => {
      const missing = match.incomplete ? 'Could not check all alliance tickers; try again.'
        : 'not found. Coalitions are not in EVE’s data; add their member alliances.';
      const description = match.kind === 'missing' ? missing : `${esc(match.name)} (${match.system_ids.length} systems)`;
      return `<li>${esc(match.input)}: ${description}</li>`;
    }).join('');
    $('area-body').innerHTML = `
      ${matches ? `<ul class="muted">${matches}</ul>` : ''}
      <p class="muted">Constellations your characters can use (best first). The pickup round only visits systems in these.</p>
      <div class="cons">${(a.constellations || []).map(c => `<label><input type="checkbox" value="${c.id}" ${sel.has(c.id) ? 'checked' : ''}>
        ${esc(c.name)} <span class="muted">${esc(c.region)} · ${c.systems} systems${c.has_colonies ? ' · your colonies' : ''}</span></label>`).join('')}</div>
      <label>Drop-off (where you collect products and ship them from)
        <select id="area-hub"><option value="">Auto: nearest courier pickup within 3 jumps of the best spot, otherwise the best PI system</option>
        ${(a.systems || []).map(n => `<option ${n === (st.hub_system || '') ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>
      <p class="muted">Also on the <a href="/pi/plan/area">Area page</a>, with every system listed.</p>`;
    const apply = async () => {
      const ids = [...det.querySelectorAll('input[type=checkbox]:checked')].map(x => +x.value);
      areaSeq++;
      seq++;
      comparisonRequest?.abort();
      clearTimeout(prefetchTimer);
      if (!ids.length) { $('area-summary').textContent = 'Choose at least one constellation below.'; st.selected_constellations = []; delete results[step.id]; setNext(nextReason(step)); setHint('Select at least one constellation.'); return; }
      st.auto_area = false;
      if ($('auto-area')) $('auto-area').checked = false;
      st.selected_constellations = ids; st.hub_system = $('area-hub').value;
      delete results[step.id];
      paint(step);
      saveStatus('Area preview: Continue saves it');
      loadArea(st.extra_area || null, false, true);
    };
    det.querySelectorAll('input[type=checkbox]').forEach(x => x.onchange = apply);
    $('area-hub').onchange = apply;
    load(step);
  };
  if ($('auto-area')) $('auto-area').onchange = () => {
    st.auto_area = $('auto-area').checked;
    if (st.auto_area) st.hub_system = '';
    delete results[step.id];
    loadArea(st.extra_area || null);
  };
  $('find-area').onclick = () => {
    const search = $('area-search').value.trim();
    if (!search) return;
    st.extra_area = search;
    st.selected_constellations = [];
    st.hub_system = '';
    seq++;
    comparisonRequest?.abort();
    clearTimeout(prefetchTimer);
    delete results[step.id];
    setNext(nextReason(step));
    loadArea(search, true);
  };
  loadArea(st.extra_area || null);
}

// Save the answer on screen, with the buttons locked meanwhile. False (and a message) if it failed.
async function commit(step, target) {
  saving = true;
  setNext(nextReason(step));
  drawTrack();
  saveStatus('Saving…');
  const result = await save(step, target);
  saving = false;
  if (result.error || result.superseded) {
    saveStatus('Answer not saved');
    setHint(result.error || 'Try saving your answer again.');
    setNext(nextReason(step));
    drawTrack();
    return false;
  }
  saveStatus('Saved', {fade: true});
  return true;
}

// Saves only what was picked (or seen pre-selected) on this question and its fine-tune settings, never stale fields.
// The step's fine-tune settings count as answered with it: they were on screen, under its answers (#425).
async function save(step, target) {
  const id = picks[step.id];
  const o = answerOf(step, id);
  const extras = extrasOf(step);
  const tuned = extras.map(x => picks[x.id] !== undefined && answerOf(x, picks[x.id])).filter(Boolean);
  const body = {answered: [...new Set([...answered, step.id, ...extras.map(x => x.id)])], guide_step: target};
  if (o) Object.assign(body, o.patch);
  tuned.forEach(t => Object.assign(body, t.patch));
  if (step.isArea) Object.assign(body, {auto_area: !!st.auto_area, selected_constellations: st.selected_constellations, hub_system: st.hub_system || '', extra_area: st.extra_area || ''});
  if (step.isArea && st.area_self_haul_preview && !answered.has('sell')) Object.assign(body, SELL.self);
  const result = await AC.post(API + '/save', body);
  if (result.ok) {
    answered.add(step.id);
    extras.forEach(x => answered.add(x.id));
    Object.assign(saved, o ? o.patch : {}, ...tuned.map(t => t.patch));
    if (step.isArea && st.area_self_haul_preview && !answered.has('sell')) Object.assign(saved, SELL.self);
    if (step.id === 'sell') delete st.area_self_haul_preview;
    dropOverriddenPicks(step, o ? o.patch : {});
  }
  return result;
}
// An answer can set another step's fields too ("own production only" at Selling sets Buying, #431). Another step's
// pick made earlier on this page that no longer matches is dropped, so that step reopens on the saved answer
// instead of putting its old pick back on Continue, and its answers are listed again (the tracker names it right).
function dropOverriddenPicks(step, patch) {
  const fields = Object.keys(patch);
  for (const q of [...STEPS, ...Object.values(EXTRAS)]) {
    if (q === step || picks[q.id] === undefined || !q.match || !(q.options || []).some(o => fields.some(f => f in (o.patch || {})))) continue;
    if (q.match(st) === picks[q.id]) continue;
    delete picks[q.id];
    if (STEPS.includes(q)) q.options = stepOptions(q);
  }
}

// ---- the result -----------------------------------------------------------------------------
async function showPlan() {
  const my = ++seq;
  $('q').dataset.step = 'plan';
  $('q').innerHTML = `
    <div class="eyebrow">Plan result</div>
    <h2 id="question-title" tabindex="-1">Checking your setup…</h2>
    <p class="muted chips-note">Change any answer in the steps above: the others stay as they are.</p>
    <div id="planbar" role="status" aria-live="polite"></div>
    <div id="plan-compare"></div>
    <div id="plan-worth"></div>
    <div class="todo" id="build-instructions" hidden><h6 class="no-margin">What to do now</h6><ol>
      <li><a href="#" id="tpl-link">Download the templates</a> and copy them into <code>Documents/EVE/PlanetaryInteractionTemplates</code>.</li>
      <li>For each character below, place a command center on the listed planet and load the template shown.</li>
      <li>Then go to <span id="operate-instruction">Operate</span>: it tracks extractors, pickups and what to sell where, straight from ESI.</li>
    </ol></div>
    <div id="planres" aria-busy="true"><p class="plan-progress" id="plan-progress" role="status" aria-live="polite">${esc(FLOW.planStage(0))}</p>
      <div class="skel skel-tall"></div><div class="skel"></div><div class="skel skel-wide"></div></div>
    <section class="home-reach where-run" id="where-run" aria-live="polite" hidden></section>
    <div class="nav">
      <button class="outline secondary" id="back">${AC.icon('arrow-left')} Back</button>
      <span id="operate-handoff"></span>
    </div>`;
  $('back').onclick = () => navigate(backIndex());
  operateHandoff(PLANS.some(p => p.active), 'Calculating your plan…');
  // Staged progress words while the plan is worked out (it can take a while with market checks), in a live region.
  const started = Date.now();
  let queued = false;
  const stage = setInterval(() => {
    const el = $('plan-progress');
    if (my !== seq || !el) { clearInterval(stage); return; }
    const text = queued ? 'AstraCore is busy, your plan is queued…' : FLOW.planStage(Date.now() - started);
    if (el.textContent !== text) el.textContent = text;
  }, 500);
  const res = await AC.post(API + '/suggest', {}, {onBusy: () => {
    queued = true;
    if (my === seq && $('plan-progress')) $('plan-progress').textContent = 'AstraCore is busy, your plan is queued…'; }});
  clearInterval(stage);
  if (my !== seq || res.superseded) return;
  $('planres').removeAttribute('aria-busy');
  if (res.error) {
    $('question-title').textContent = res.empty_plan ? 'No colonies fit this setup yet.' : 'Your plan is unavailable.';
    $('planres').innerHTML = `<div class="flash warn"><span>${errorHTML(res)}${stepLinks(res.error_steps)}</span><button class="outline" id="retry-plan">Retry plan</button></div>`
      + AC.planWarningsHTML(res.warnings, {steps: stepNames()});
    operateHandoff(PLANS.some(p => p.active), 'Plan unavailable');
    $('retry-plan').onclick = () => showPlan();
    linkSteps($('planres'));
    return;
  }
  $('question-title').textContent = 'Your operation, mapped out.';
  EXPORT_Q = '?result=' + encodeURIComponent(res.result_id);
  $('planres').innerHTML = planHTML(res, {steps: stepNames(), collapseCharacters: true});
  linkSteps($('planres'));
  $('plan-compare').innerHTML = activeComparison(res);
  showWorth(res);
  $('build-instructions').hidden = false;
  fillYieldBand();
  $('tpl-link').href = EXPORT + '/templates.zip' + EXPORT_Q;
  planBar(res.result_id);
  loadWhereRun();
}

// Is the plan worth your time (#497)? Its trips, and what they earn an hour, against what you make an hour
// elsewhere if you say so (compare_isk_hour). Only compared: the planner never weighs time at that rate, since a
// ratting rate charged on every trip leaves a plan empty (#464). Restarts and logins fit in logins you make anyway.
function worthHTML(res) {
  const f = res.facts || {}, t = res.totals || {};
  const week = t.isk_per_week ?? (t.isk_per_day == null ? null : t.isk_per_day * 7);
  const trips = f.minutes_on_trips, logins = f.minutes_in_logins;
  if (trips == null || !(week > 0)) return '';
  const perTrip = AC.hourlyIsk(week, trips), mine = +st.compare_isk_hour || 0;
  const unpriced = (res.self_haul && !res.self_haul_trip ? ' Your own trip to the hub is not in it.' : '') +
    (st.rounds_anyway ? ' Flying through your travel range isn’t in it: you’re out there anyway.' : '');
  let verdict = '';
  if (mine && perTrip != null) verdict = perTrip >= mine
    ? `<p><b>Worth it.</b> Its trips earn more than the ${iskRound(mine)} ISK an hour you make elsewhere, even when they take that time.</p>`
    : `<p><b>Worth it in spare time, not instead of that.</b> Its trips earn less than the ${iskRound(mine)} ISK an hour you make elsewhere: fly them when you wouldn't earn that anyway (between fleets, while docked up, before logging off). ${goalId() === 'passive' ? '' : 'Set and forget at Goal asks the fewest trips.'}</p>`;
  return `<div class="advice worth"><h6>${AC.icon('timer')} Worth your time?</h6>
    <p>About ${isk(week)} ISK a week for ${duration(trips)} of trips (${st.rounds_anyway ? '' : 'stops, '}customs-office pickups, hauling and restocks)${perTrip == null ? '' : `: about <b>${iskRound(perTrip)} ISK an hour of trips</b>`}.${logins ? ` Plus ${duration(logins)} of restarts and logins, from anywhere, in logins you make anyway.` : ''}${unpriced}</p>
    ${verdict}
    <form class="worth-form" id="worth-form"><label>What you make an hour elsewhere, all your accounts together (M ISK)
      <input name="rate" inputmode="decimal" autocomplete="off" placeholder="e.g. 60" value="${mine ? esc(String(Math.round(mine / 1e6))) : ''}"></label>
      <button type="submit" class="outline">${mine ? 'Update' : 'Compare'}</button></form>
    <p class="muted"><small>Only for this comparison: the planner never weighs your trips at this rate.</small></p></div>`;
}
function showWorth(res) {
  const box = $('plan-worth'); if (!box) return;
  box.innerHTML = worthHTML(res);
  const form = $('worth-form'); if (!form) return;
  form.onsubmit = async e => {
    e.preventDefault();
    const raw = String(form.rate.value || '').trim().replace(',', '.');
    const value = raw === '' ? 0 : Math.max(0, +raw) * 1e6;
    if (!Number.isFinite(value)) return;
    const result = await AC.post(API + '/save', {compare_isk_hour: value});
    if (!result.ok) { saveStatus('Not saved'); return; }
    st.compare_isk_hour = saved.compare_isk_hour = value;
    showWorth(res);
    $('worth-form')?.rate?.focus();
  };
}

// Ticking "Never produce" or saying what a scan showed on the result: saved, then the plan is worked out again.
async function onNeverProduce(names) {
  const my = seq;
  const r = await AC.post(API + '/save', {product_blacklist: names});
  if (my !== seq) return;
  if (r.ok) { st.product_blacklist = saved.product_blacklist = names.join(', '); }
  showPlan();
}
function onRichnessSaved() { showPlan(); }

// Warnings on the result link to the question that changes them ("Change Area"). A fine-tune setting keeps its own
// name ("Change Teamwork") and opens its step with Fine-tune unfolded.
const stepNames = () => Object.fromEntries([...STEPS.filter(s => s.options), ...Object.values(EXTRAS)].map(s => [s.id, s.title]));
// An error that says what would help (service._never_negative, #474): each option links to its step, or to your own
// couriers on Plan assumptions. Other errors are their text.
function errorHTML(res) {
  if (!res.error_help || !res.error_lead) return esc(res.error);
  const names = stepNames();
  const parts = res.error_help.map(h => h.step && names[h.step] ? `<a href="#" data-step="${esc(h.step)}">${esc(h.text)}</a>`
    : h.link === 'own_couriers' ? `<a href="${esc(SETTINGS_URL)}#own-couriers">${esc(h.text)}</a>` : esc(h.text));
  const list = parts.length > 1 ? `${parts.slice(0, -1).join(', ')}, or ${parts[parts.length - 1]}` : parts.join('');
  return `${esc(res.error_lead)} What would help: ${list}.`;
}
function stepLinks(ids) {
  const names = stepNames();
  const links = (ids || []).filter(id => names[id]).map(id => `<a href="#" data-step="${esc(id)}">Change ${esc(names[id])}</a>`);
  return links.length ? ` <span class="note-links">${links.join(' · ')}</span>` : '';
}
function linkSteps(root) {
  root.querySelectorAll('a[data-step]').forEach(a => a.onclick = e => {
    e.preventDefault();
    const host = hostOf(a.dataset.step), i = STEPS.indexOf(host);
    if (i < 0) return;
    if (EXTRAS[a.dataset.step]) fineTuneOpen.add(host.id);
    navigate(i);
  });
}

// Two identical rows say nothing: the comparison waits until an answer changes the plan.
function samePlanFigures(res, active) {
  const a = res.totals || {}, b = active.totals || {};
  return ['isk_per_day', 'colonies', 'systems', 'm3_per_week', 'restarts_per_week'].every(k => Math.round(a[k] || 0) === Math.round(b[k] || 0));
}
// This plan next to the active one, before deciding whether to replace it.
function activeComparison(res) {
  const active = PLANS.find(p => p.active);
  if (!active || !res.facts || samePlanFigures(res, active)) return '';
  return `<details class="compare-box" open><summary>Compare with your active plan</summary>
    ${AC.compareTableHTML({caption: 'This plan compared with your active plan', first: 'Plan', rows: [
      {label: 'This plan', note: 'from your answers, not saved yet', totals: res.totals, facts: res.facts, current: true},
      {label: active.label, note: 'active plan', totals: active.totals, facts: active.facts},
    ]})}
    <p class="muted compare-note">Compare every saved plan on <a href="${esc(OPERATE_URL)}#plan-status">Operate</a>.</p></details>`;
}

function operateHandoff(ready, message = 'Saving your plan…') {
  $('operate-handoff').innerHTML = ready
    ? `<a role="button" class="outline" href="${esc(OPERATE_URL)}">Go to Operate ${AC.icon('arrow-right')}</a>`
    : `<button class="outline" disabled>${esc(message)}</button>`;
  $('operate-instruction').innerHTML = ready ? `<a href="${esc(OPERATE_URL)}">Operate</a>` : 'Operate';
}

function planSaveFailure(result, retry) {
  const message = esc(result.error || 'Could not save your plan.');
  $('planbar').innerHTML = `<div class="flash warn"><span>${message} Your build list is ready; saving it lets Operate track it.</span><button class="outline" id="retry-save-plan">${result.stale ? 'Recalculate plan' : 'Retry save'}</button></div>`;
  operateHandoff(PLANS.some(p => p.active), 'Save your plan to continue');
  $('retry-save-plan').onclick = result.stale ? () => showPlan() : retry;
}

async function planBar(resultId) {
  const my = seq;
  const active = PLANS.find(p => p.active);
  if (!active) {
    $('planbar').textContent = 'Saving your plan…';
    operateHandoff(false);
    const r = await AC.post(API + '/plans', {result_id: resultId, label: '', active: true});
    if (my !== seq) return;
    if (r.ok) { setSaved(r); $('planbar').innerHTML = `<div class="flash">Saved as <b>${esc(r.label)}</b> and set as your active plan. Operate compares what you build against it.</div>`; }
    else planSaveFailure(r, () => planBar(resultId));
    return;
  }
  $('planbar').innerHTML = `<div class="planbar">
      <span class="muted">Your active plan is <b>${esc(active.label)}</b> (${isk(active.totals.isk_per_day * 7)}/week).</span>
      <input id="plan-label" placeholder="Name, e.g. Max ISK with P4" maxlength="80" aria-label="Plan name">
      <button class="outline" id="plan-save">Save as new plan</button>
      <button id="plan-active">Save and set as active plan</button></div>`;
  const doSave = async activate => {
    $('plan-save').disabled = true;
    $('plan-active').disabled = true;
    const r = await AC.post(API + '/plans', {result_id: resultId, label: $('plan-label').value, active: activate});
    if (my !== seq) return;
    if (r.ok) { setSaved(r); $('planbar').innerHTML = `<div class="flash">Saved as <b>${esc(r.label)}</b>${r.active ? ' and set as your active plan' : ''}.</div>`; }
    else if (r.stale) planSaveFailure(r, () => planBar(resultId));
    else {
      $('plan-save').disabled = false;
      $('plan-active').disabled = false;
      $('planbar').querySelector('.plan-save-error')?.remove();
      $('planbar').insertAdjacentHTML('beforeend', `<p class="bad plan-save-error" role="status">${esc(r.error || 'Could not save.')}</p>`);
    }
  };
  $('plan-save').onclick = () => doSave(false);
  $('plan-active').onclick = () => doSave(true);
}
function setSaved(r) {
  operateHandoff(true);
  if (Array.isArray(r.plans)) PLANS.splice(0, PLANS.length, ...r.plans);
  EXPORT_Q = '?plan=' + r.id;
  document.querySelectorAll('a[data-export]').forEach(a => a.href = EXPORT + '/' + a.dataset.export + EXPORT_Q);
  $('tpl-link').href = EXPORT + '/templates.zip' + EXPORT_Q;
}

// Home in a trade hub (#512): the tracker names the Selling answer as its step shows it from the first paint, not
// "Courier to Jita / Amarr". stepOptions() keeps working from the original answers (allOptions).
{
  const sell = STEPS.find(s => s.id === 'sell');
  if (sell && SELL_COVERAGE.trade_hub && !SELL_COVERAGE.courier) {
    sell.allOptions = [...sell.options];
    sell.options = sell.options.map(atHubOption);
  }
}
go(cur, false);
