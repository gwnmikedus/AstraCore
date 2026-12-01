// Explaining surprising planner outcomes (browser side): when two incomes count as "about the same",
// and why a plan stops below the product tier it may use. Pure functions; the "?" itself is js/help.js.
(function () {
  // ISK differences under 1% or 0.5M/day are noise, not a reason to prefer an answer.
  const ABOUT_SAME_ISK = 0.5e6, ABOUT_SAME_SHARE = 0.01;
  function aboutSame(a, b) {
    if (a == null || b == null) return false;
    return Math.abs(b - a) < Math.max(ABOUT_SAME_ISK, ABOUT_SAME_SHARE * Math.max(Math.abs(a), Math.abs(b)));
  }

  // Where each higher tier dropped out (#410): `need.dropouts` = {tier: [{product, code, text, util}]} from
  // planner/dropouts.py, most promising first. Candidates that pass every gate are named; a tier where none
  // does names its first one's gate (no template, skill, planet or quote). Plans saved before #410 lack it.
  function dropoutLines(need, perTier = 2) {
    const out = [];
    for (const [tier, rows] of Object.entries(need.dropouts || {}).sort((a, b) => a[0] - b[0])) {
      const open = (rows || []).filter(r => r.util != null);
      const shown = (open.length ? open : (rows || []).slice(0, 1)).slice(0, perTier);
      if (shown.length) out.push(`Where P${tier} dropped out: ` + shown.map(r => `${r.product}: ${r.text}`).join(' '));
    }
    return out;
  }

  // `need` is a plan's tier_need (planner/optimizer.py): {allowed, used, miners, factory_miners: {tier: n},
  // buying, teamwork, margins: {tier: {product, pct, buying}}}; plans saved before #225/#226 lack the last three.
  // Returns null when the plan uses every tier it may, otherwise
  // {short, question, text}: `short` for the card ("Same plan as Up to P2"), `question` names its "?"
  // and `text` answers it.
  // opts.same: the plan for the lower answer is the same one; opts.sameLabel: that answer's name.
  function tierHelp(need, {same = false, sameLabel = ''} = {}) {
    if (!need || !(need.used >= 1) || !(need.allowed > need.used)) return null;
    const next = Math.max(2, need.used + 1);
    const n = (need.factory_miners || {})[String(next)];
    const miners = +need.miners || 0;
    const m = (need.margins || {})[String(next)];
    const short = same && sameLabel ? `Same plan as ${sameLabel}`
      : need.used === 1 ? 'Uses no factories' : `Builds up to P${need.used} only`;
    const parts = [];
    // #524: the search for the tiers the pilot allows gave up, so the plan comes from need.fallback
    if (need.fallback) parts.push(`The planner couldn’t finish its search for chains up to P${need.allowed} in your area, ` +
      `so this is the best plan it found up to P${need.fallback}. A smaller area, fewer products or a lower tier lets it search further.`);
    if (m) parts.push(`The best P${next} step, ${m.product}, ${m.pct > 0 ? `earns ${m.pct}%` : `earns nothing (${m.pct}%)`} over its inputs after customs, ` +
      (m.buying ? 'each input at the cheaper of buying it or selling your own.' : 'valuing your own inputs at what they would sell for.'));
    if (!need.buying) parts.push(n && miners
      ? `At full speed, a typical P${next} factory uses about ${n} ${n === 1 ? 'miner’s' : 'miners’'} output; this plan has ${miners}. This is a full-speed estimate, not a minimum colony count: factories can run partially.`
      : 'Higher-tier factories need their complete input chain and suitable planets.');
    parts.push(...dropoutLines(need));
    if (need.buying === false) parts.push('Buying inputs is off, so every input must come from your own colonies.');
    if (need.teamwork === false) parts.push('Your characters don’t supply each other, so a chain must fit one character’s slots.');
    if (!need.fallback) parts.push('The planner adds a factory only when the ISK justifies its colonies, purchases and logistics.');
    return {short, question: `Why no P${next} factories?`, text: parts.join(' ')};
  }

  // #555: the one plain reason a plan stops below the tier it may use, said on the card and the result itself, not
  // only behind the "?". Most decisive first: buying off (a factory needs more miners than the plan has), then a
  // factory that loses ISK (naming the customs tax when it is the assumed fallback), then buyers too few.
  function tierReason(need) {
    if (!need || !(need.used >= 1) || !(need.allowed > need.used)) return '';
    const next = Math.max(2, need.used + 1), top = need.allowed;
    const tiers = top > next ? `P${next} or P${top}` : `P${top}`;
    const rows = Object.entries(need.dropouts || {}).filter(([t]) => +t > need.used).flatMap(([, r]) => r || []);
    const codes = new Set(rows.flatMap(r => [r.code, ...(r.reasons || []).map(x => x.code)]));
    const fm = need.factory_miners || {}, miners = +need.miners || 0;
    if (need.buying === false && (codes.has('own_chain') || (+fm[String(next)] || 0) > miners)) {
      const t = fm[String(top)] ? top : next, n = +fm[String(t)] || 0;
      return `No ${tiers}: buying inputs is off, so your own miners must feed every factory` +
        (n && miners ? `, and one P${t} factory needs the output of about ${n} miners (this plan has ${miners})` : '') +
        '. Allow buying inputs at Buying to make them.';
    }
    const priced = rows.filter(r => r.per_day != null), lose = r => r.per_day <= 0;
    if (priced.some(lose)) {
      const c = need.customs || {};
      return `No ${tiers}: ${priced.every(lose) ? 'every candidate factory' : 'the most promising factories'} would lose ISK here after customs tax` +
        (c.assumed && c.pct != null ? ` (assumed ${c.pct}%: AstraCore can't read your customs offices' rate)` : '') +
        ', couriers and restocks.' + (c.assumed ? ' If you pay less customs tax, set your rate under Plan assumptions.' : '');
    }
    if (codes.has('thin_book')) return `No ${tiers}: buyers for these products can't take a factory's output here.`;
    const first = rows.find(r => r.text);
    return first ? `No ${tiers}: ${first.product}: ${first.text}` : '';
  }

  window.AC = Object.assign(window.AC || {}, {aboutSame, tierHelp, dropoutLines, tierReason});
})();
