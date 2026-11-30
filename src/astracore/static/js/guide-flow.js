// Guided plan wizard: the small decisions the page shows in words (js/guide.js uses them). No DOM here,
// so node --test checks them directly (tests/test_guide_flow.cjs).
(function (root) {
  // Why Continue can't go on yet, in a few words next to it; '' = it can. Buttons are never disabled
  // silently: the reason is visible and read out with the button (aria-describedby).
  function continueReason({saving = false, routine = false, isArea = false, hasArea = true, comparing = false,
                           pick = null, pickReady = false, pickError = false} = {}) {
    if (saving) return 'Saving your answer…';
    if (isArea && !hasArea) return 'Choose an area to continue';
    if (routine) return pick == null ? 'Pick an answer to continue' : '';
    if (pickError) return 'Pick another answer to continue';
    if (pick == null) return comparing ? 'Comparing setups… pick an answer once it shows its numbers' : 'Pick an answer to continue';
    if (!pickReady) return 'Waiting for this answer’s numbers…';
    return '';
  }

  // Why a step on the tracker can't be opened yet: the first question still open before it.
  // steps: [{id, title, answered}] in order (the questions, then the result); index: the step asked about.
  function trackLockReason(steps, index, {saving = false} = {}) {
    if (saving) return 'Saving your answer…';
    const open = steps.slice(0, index).find(s => !s.answered && !s.result);
    return open ? `Finish the ${open.title} step first` : '';
  }

  // What the result says while the plan is worked out: honest stages, not a promise of how long it takes.
  const PLAN_STAGES = [
    [0, 'Comparing setups for your characters…'],
    [2500, 'Checking market depth for what you’d sell…'],
    [6000, 'Planning pickup routes and batches…'],
    [10000, 'Writing your build list…'],
    [16000, 'Still working: big areas and many characters take longer…'],
  ];
  function planStage(elapsedMs) {
    let text = PLAN_STAGES[0][1];
    for (const [at, label] of PLAN_STAGES) if (elapsedMs >= at) text = label;
    return text;
  }

  // The tracker's progress line as a fraction (drawn with transform: scaleX, never width).
  function progressScale(position, questions) {
    if (!(questions > 0)) return 0;
    return Math.min(1, Math.max(0, position / questions));
  }

  // Which way a step change slides: forward to a later step, back to an earlier one.
  function stepDirection(from, to) {
    return to > from ? 'forward' : to < from ? 'back' : '';
  }

  // Where the wizard opens: the first question still open, by its id. Only a fully answered setup uses the saved
  // position, so a position saved with another step order (#425) never opens the wrong question.
  function resumeStep(steps, settings) {
    const answered = new Set(settings.answered || []);
    const first = steps.findIndex(step => step.options &&
      (!answered.has(step.id) || (step.id === 'home' && !settings.home_system)));
    if (first >= 0) return first;
    return Math.max(0, Math.min(+settings.guide_step || 0, steps.length - 1));
  }

  // Market access from the drop-off (#377), shown at the start of Products and Buying: those cards are
  // valued with these markets (and, once it is answered, the Selling route, #425). coverage = the server's selling_coverage
  // ({local, buyback, courier, trade_hub}); selfHaul = the cards assume the pilot's own trip to Jita/Amarr.
  // Returns {limited, summary, why}: limited = no courier, trade hub or own trip reaches Jita or Amarr,
  // so only the home market (and a buyback) values products and sells inputs. `why` explains, in plain words,
  // why Products and Buying answers can't change the plan then; '' when they can.
  function marketAccess(coverage, {home = '', homeMarket = '', selfHaul = false} = {}) {
    const c = coverage || {};
    const from = home ? ` from ${home}` : '';
    const market = homeMarket ? `your home market (${homeMarket})` : 'your home market';
    const channels = [];
    if (c.local) channels.push(homeMarket ? `home market (${homeMarket})` : 'home market');
    if (c.buyback) channels.push(c.buyback.name || 'corp buyback');
    if (c.trade_hub) channels.push('trade hub');
    else if (c.courier) channels.push('courier to Jita / Amarr');
    else if (selfHaul) channels.push('your own trip to Jita / Amarr');
    const reaches = !!(c.courier || c.trade_hub || selfHaul);
    const joined = channels.length > 1 ? `${channels.slice(0, -1).join(', ')} and ${channels[channels.length - 1]}` : channels[0];
    if (!channels.length) return {limited: false, summary: '', why: ''};
    if (reaches) return {limited: false, summary: `Market access${from}: ${joined}.`, why: ''};
    const sale = c.buyback
      ? `products are valued at ${market} and ${c.buyback.name || 'the corp buyback'} only, and inputs can only be bought from what’s for sale at home`
      : `every product is valued at ${market} only: P3 and P4 have few or no buyers there, and inputs can only be bought from what’s for sale there`;
    return {limited: true, summary: `Market access${from}: ${joined} only.`,
      why: `No courier or trade hub is reachable${from}, so ${sale}. ` +
           'To reach Jita or Amarr, change your Selling step to haul there yourself.'};
  }

  // Which selling route Products and Buying cards are valued with (#391). Selling is asked before them (#425), so
  // they normally use that answer; should it still be open (an older setup), they assume the best-paying route the drop-off reaches: with a courier (or at a
  // trade hub) that's Jita / Amarr with sell orders listed, which also covers selling into buy orders. Without
  // one it's the pilot's own trip ('own', said by the own-trip note) or the home market ('', explained by
  // marketAccess). Once Selling is answered the cards use that answer. Returns {route, text}:
  // route = 'answer' | 'best' | 'own' | '' and text = the sentence the step shows ('' = nothing to add).
  function cardSelling(coverage, {sellAnswered = false, sellLabel = '', ownTrip = false} = {}) {
    const c = coverage || {};
    if (sellAnswered) return {route: 'answer', text: sellLabel ? `These cards use your Selling answer: ${sellLabel}.` : ''};
    if (ownTrip) return {route: 'own', text: ''};
    if (!c.courier && !c.trade_hub) return {route: '', text: ''};
    const where = c.courier ? 'courier to Jita / Amarr' : 'sell at the trade hub';
    return {route: 'best', text: `Until you choose at Selling, these cards assume the best-paying route: ${where} and list sell orders. ` +
      'Selling then compares it with simpler routes.'};
  }

  // Do answers that allow more (a higher tier, a bigger buy budget) leave the plan as it is? rows: one per
  // answer in order, {value, mix, capital} or null for a card without a plan; same(a, b): ISK about the same.
  // 'all' = every answer gives the same plan, 'some' = at least one gives the same plan as the answer before it.
  function alikeAnswers(rows, same) {
    const ok = (rows || []).filter(Boolean);
    if (ok.length < 2 || ok.length < rows.length) return '';
    const alike = (a, b) => a.mix === b.mix && Math.round(a.capital || 0) === Math.round(b.capital || 0) && same(a.value, b.value);
    if (ok.every(r => alike(ok[0], r))) return 'all';
    return ok.some((r, i) => i > 0 && alike(ok[i - 1], r)) ? 'some' : '';
  }

  // "Where should I run PI?" (#393): which option to recommend once every option's plan is in, and why.
  // options: [{id: 'stay'|'best_area'|'courier'|'wider', system, moves, jumps_from_home}] (planner/bases.py
  // decision); cards: {id: whatif card}; hourIsk: the pilot's value of an hour. Plans are compared by ISK/day
  // minus the value of the time they take (the same yardstick as every other question). A move also costs
  // things no plan counts (clones, assets, a jump clone), so it is only recommended when it earns clearly
  // more than staying: at least MOVE_MARGIN of staying's ISK. Returns null until there is a plan to stay with.
  const MOVE_MARGIN = 0.1;
  function whereToRun(options, cards, {hourIsk = 0} = {}) {
    const ok = (options || []).filter(o => cards[o.id] && !cards[o.id].error && cards[o.id].totals);
    const stay = ok.find(o => o.id === 'stay');
    if (!stay) return null;
    const isk = o => +cards[o.id].totals.isk_per_day || 0;
    // trips only (#497): restarts and logins fit in any login and are never weighed
    const minutes = o => { const f = cards[o.id].facts || {}; return +(f.minutes_on_trips ?? f.minutes_per_week) || 0; };
    const net = o => isk(o) - minutes(o) / 60 / 7 * hourIsk;
    const worth = o => !o.moves || isk(o) - isk(stay) >= MOVE_MARGIN * Math.max(isk(stay), 0);
    const better = ok.filter(o => o.id !== 'stay' && net(o) > net(stay));
    const best = better.filter(worth).sort((a, b) => net(b) - net(a))[0];
    const delta = o => ({isk: isk(o) - isk(stay), minutes: minutes(o) - minutes(stay)});
    if (!best) {
      const close = better.sort((a, b) => net(b) - net(a))[0];
      return {id: 'stay', system: stay.system, delta: close ? delta(close) : null, other: close ? close.id : null,
        why: close ? 'small_gain' : 'best'};
    }
    let why = best.id;
    const stayStage = +((cards.stay.facts || {}).stage_jumps) || 0;
    const bestStage = +((cards[best.id].facts || {}).stage_jumps) || 0;
    if (best.id === 'courier' && stayStage > bestStage) why = 'courier_stage';
    return {id: best.id, system: best.system, delta: delta(best), stage_jumps: stayStage, why};
  }

  // Which answers a question's cards were planned with (#408): a short key of the comparison's base settings,
  // leaving out the fields the question's own answers set (each card overrides those with its patch). The
  // request sends it, the server echoes it on every card, and the page only shows cards whose key matches the
  // answers on screen: a card from before a change (another Travel range, say) is dropped, never mixed in.
  function answersKey(base, options = []) {
    const own = new Set((options || []).flatMap(o => Object.keys((o && o.patch) || {})));
    const stable = value => Array.isArray(value) ? `[${value.map(stable).join(',')}]`
      : value && typeof value === 'object'
        ? `{${Object.keys(value).sort().map(k => `${JSON.stringify(k)}:${stable(value[k])}`).join(',')}}`
        : JSON.stringify(value === undefined ? null : value);
    const kept = Object.fromEntries(Object.entries(base || {}).filter(([k, v]) => !own.has(k) && v !== undefined));
    const text = stable(kept);
    let hash = 5381;   // djb2: short enough to echo on every card, and only compared for equality
    for (let i = 0; i < text.length; i++) hash = (hash * 33 + text.charCodeAt(i)) >>> 0;
    return `a${hash.toString(36)}${text.length.toString(36)}`;
  }
  // Whether a streamed card belongs to the comparison on screen. Cards without a key (an older server) pass.
  function cardMatches(card, key) {
    return !!card && (card.basis == null || card.basis === key);
  }

  // Why an answer card is never the suggestion (#409), in the words its card shows: the suggestion leaves out
  // answers whose figure rests on something the planner can't check or doesn't price, and the card says which.
  // card = a whatif card; higherThan = the suggested answer's label when this card earns more after time costs.
  // Returns null for a card that can be suggested, else {keys, text}: keys name the reasons
  // ('regional' = unverified regional buyer, order range and access; 'policy' = own hauling with a known trip,
  // never suggested because fuel and loss risk are not priced; 'trip_estimate' = the trip time is an estimate
  // because the gate distance isn't known; 'trip_unknown' = no trip time at all, as in plans saved before it).
  function exclusionReason(card, {homeMarket = '', higherThan = ''} = {}) {
    if (!card || card.error) return null;
    const reasons = [];
    if (card.home_sale_unverified) reasons.push(['regional',
      `it sells into regional buy orders${homeMarket ? ` in ${homeMarket}` : ''} whose buyers, range and access AstraCore can’t verify`]);
    if (card.self_haul) {
      const trip = card.self_haul_trip;
      const named = trip ? (trip.hubs || []).filter(h => h.out_m3 || h.in_m3).map(h => h.hub) : [];
      const to = named.length > 1 ? ` to ${named.join(' and ')}` : trip && trip.hub ? ` to ${trip.hub}` : ' to the hub';
      // A jump freighter trip (#427) prices its isotopes; its cyno alt and jump fatigue aren't.
      const jump = !!trip && trip.ship === 'jump';
      const unpriced = jump ? 'your cyno alt, jump fatigue and loss risk are not priced' : 'fuel and loss risk are not priced';
      // Every hub the batch goes to, each with its own distance (#432); plans without per-hub figures name one.
      const hubs = trip ? (trip.hubs || []).filter(h => h.out_m3 || h.in_m3) : [];
      const legs = hubs.length ? hubs : trip ? [{...((trip.hubs || []).find(h => h.hub === trip.hub) || {}), hub: trip.hub, jumps: trip.jumps}] : [];
      const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
      const route = legs.map(h => (jump && h.cyno_jumps && !h.gates_only
        ? `${plural(h.cyno_jumps, 'cyno jump')} and ${plural(h.gate_jumps, 'gate')}` : plural(h.jumps, 'jump')) +
        (h.hub ? ` to ${h.hub}` : ' to the hub')).join(' and ');
      if (!trip) reasons.push(['trip_unknown', 'it relies on your own trip, whose time isn’t known for this plan, and fuel and loss risk are not priced']);
      else if ((trip.jumps == null && !(jump && main.cyno_jumps)) || trip.estimated) reasons.push(['trip_estimate',
        `the trip${to} is an estimate (about ${trip.minutes_per_trip} min per round trip, ${jump ? 'the star map isn’t loaded yet' : 'the gate distance isn’t known'}), and ${unpriced}`]);
      else reasons.push(['policy', `AstraCore never suggests hauling yourself, because ${unpriced}. ` +
        (trip.anyway ? `You fly there anyway, so the trip (${route}) isn’t charged` : `Your time does include the trip (${route})`)]);
    }
    if (!reasons.length) return null;
    const lead = higherThan ? `Earns more than ${higherThan}, but not suggested: ` : 'Not suggested: ';
    return {keys: reasons.map(r => r[0]), text: lead + reasons.map(r => r[1]).join('. Also, ') + '.'};
  }

  // The Selling step's buyback answer (#430). bb = the server's selling_coverage.buyback (buyback.Buyback.summary()):
  // the card names the buyback, its terms and where it is. Without one the card isn't shown.
  function buybackOption(bb) {
    if (!bb || !bb.name) return null;
    const terms = `${bb.rates || 'Its own terms'}${bb.location ? ` at ${bb.location}` : ''}.`;
    return {label: `Sell to ${bb.name}`, blurb: [terms, 'Confirm you may use it and what it accepts.',
      bb.location ? 'The trip there isn’t priced.' : ''].filter(Boolean).join(' ')};
  }
  // The buyback form's summary line: what's set now.
  function buybackSummary(bb) {
    if (!bb || !bb.name) return 'None yet: add yours to compare it';
    return `${bb.name}: ${bb.rates || ''}${bb.location ? `, at ${bb.location}` : ''}`;
  }

  const api = {buybackOption, buybackSummary, exclusionReason, answersKey, cardMatches, resumeStep, continueReason, trackLockReason, planStage, progressScale, stepDirection, marketAccess, cardSelling, alikeAnswers, whereToRun, MOVE_MARGIN, PLAN_STAGES};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.AC = Object.assign(root.AC || {}, {guideFlow: api});
})(typeof window !== 'undefined' ? window : globalThis);
