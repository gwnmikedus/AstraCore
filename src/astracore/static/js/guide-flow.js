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

  // Why a step on the tracker can't be opened yet: the first main question still open before it.
  // steps: [{id, title, answered}] in order (main questions, then the result); index: the step asked about.
  function trackLockReason(steps, index, {saving = false, optionalConfirmed = true, current = -1} = {}) {
    if (saving) return 'Saving your answer…';
    const open = steps.slice(0, index).find(s => !s.answered && !s.result);
    if (open) return `Finish the ${open.title} step first`;
    const step = steps[index];
    if (step && step.result && !optionalConfirmed) return current >= 0 && steps[current] && steps[current].id === 'sell'
      ? 'Confirm and build first' : 'Confirm the Selling step first';
    return '';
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

  function resumeStep(steps, settings) {
    const answered = new Set(settings.answered || []);
    const first = steps.findIndex(step => step.options && !['share', 'chain', 'batch'].includes(step.id) &&
      (!answered.has(step.id) || (step.id === 'home' && !settings.home_system)));
    if ((!settings.home_system || !answered.has('home')) && first >= 0) return first;
    return Math.max(0, Math.min(+settings.guide_step || 0, steps.length - 1));
  }

  const api = {resumeStep, continueReason, trackLockReason, planStage, progressScale, stepDirection, PLAN_STAGES};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.AC = Object.assign(root.AC || {}, {guideFlow: api});
})(typeof window !== 'undefined' ? window : globalThis);
