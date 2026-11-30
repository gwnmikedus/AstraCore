const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const guide = readFileSync('src/astracore/modules/pi/templates/pi/guide.html', 'utf8') + readFileSync('src/astracore/static/js/guide.js', 'utf8');
const code = guide.slice(guide.indexOf('function paint(step)'), guide.indexOf('// Products step:'));

function fixture() {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, {innerHTML: '', setAttribute() {}, addEventListener() {}});
    return nodes.get(id);
  };
  // A fake card body: setting .res innerHTML builds new nodes (like a browser), parts can be patched afterwards.
  const summary = {focus(options) { this.focused = options.preventScroll; }};
  const bar = {style: {}};
  const dom = {details: null, figures: null, more: null, notes: null, builds: 0};
  const part = html => ({innerHTML: html});
  const res = {
    get innerHTML() {
      if (!dom.details) return this.html;
      return `${dom.figures.innerHTML}<details class="answer-details"${dom.details.open ? ' open' : ''}>${dom.more.innerHTML}</details>${dom.notes.innerHTML}`;
    },
    set innerHTML(value) {
      this.html = value;
      dom.builds++;
      const grab = name => (value.match(new RegExp(`<div class="answer-${name}">([\\s\\S]*?)</div>\\s*(?:<details|</details>|$)`)) || [])[1];
      if (!/class="answer-details"/.test(value)) { Object.assign(dom, {details: null, figures: null, more: null, notes: null}); return; }
      dom.details = {open: /class="answer-details"[^>]* open/.test(value),
        dataset: {key: ((value.match(/data-key="([^"]*)"/) || [])[1] || '').replace(/&quot;/g, '"')},
        addEventListener(type, callback) { this[type] = callback; }, querySelector: () => summary};
      dom.figures = part(grab('figures'));
      dom.more = part(grab('more'));
      dom.notes = part((value.match(/<div class="answer-notes">([\s\S]*)<\/div>\s*$/) || [])[1]);
    },
  };
  const card = {dataset: {id: '1'}, classList: {toggle() {}, add() {}}, setAttribute() {},
    querySelector: selector => selector === '.res' ? res : selector === '.answer-details' ? dom.details
      : selector === '.answer-details > summary' ? (dom.details && summary) : selector === '.bar i' ? bar
      : selector === '.answer-figures' ? dom.figures : selector === '.answer-more' ? dom.more
      : selector === '.answer-notes' ? dom.notes : {}};
  const result = {totals: {m3_per_week: 120, restarts_per_week: 3, systems: 2, factories: 1, transfers: 4},
    mix: 'Fictional production', holds: 2, channels: ['Example channel'], sell_net_per_cycle: 700};
  const option = {id: 1, label: 'Example answer', patch: {cycle_days: 7}};
  const context = {$, answerDetailsOpen: new Set(), results: {area: {1: result}, sell: {1: result}},
    complete: {area: true, sell: true}, picks: {area: 1, sell: 1}, saving: false, st: {selected_constellations: [1]},
    routineOnly: () => false, recommend: () => 1, emptyPlan: () => false, needsOwnTrip: () => false, setNext() {}, nextReason: () => '',
    value: () => 100, optOf: () => option, loginMinutes: () => null, tripMinutes: () => 10,
    isk: value => String(value), duration: value => String(value), count: value => String(value),
    m3: value => String(value), esc: value => String(value).replace(/"/g, '&quot;'), HELP: {}, GLOSSARY: '/pi/glossary',
    AC: {hourlyIsk: (week, min) => min > 0 && Number.isFinite(min) ? week / (min / 60) : null, icon: () => '', helpPartsFor: () => ({button: '', answer: ''})},
    advice: () => '', compareHTML: () => '', samePlanHTML: () => '',
    hourControl: {setValue() {}, setDisabled() {}}, iskPerHour: () => 0, HOUR_DEFAULT: {balanced: 0}, goalId: () => 'balanced',
    document: {querySelectorAll: () => [card]},
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  return {context, dom, res, summary, bar};
}

test('key figures stay visible while all remaining quantities and production remain in details', () => {
  const {context, dom, res} = fixture();
  context.paint({id: 'area', options: [{id: 1}]});
  const [primary, secondary] = res.innerHTML.split('<details');
  // One period (#454): income per week, like the time and hauling next to it; ISK per hour of that time in details.
  assert.match(primary, /isk-v">700<\/span>.*ISK\/week/);
  assert.doesNotMatch(res.innerHTML, /ISK\/day|\/ day/);
  assert.match(primary, /Trips \/ week/);
  assert.match(primary, /Haul \/ week/);
  assert.doesNotMatch(primary, /Restarts|Factory planets|Transfers|Batches held/);
  assert.match(secondary, /ISK \/ hour of trips<\/span><\/span><span class="metric-v">≈4200</);
  for (const term of ['Restarts / week', 'Systems', 'Factory planets', 'Transfers', 'Batches held back', 'Fictional production'])
    assert.ok(secondary.includes(term), term);
  assert.equal(dom.details.open, false);
  context.paint({id: 'sell', metric: 'sell', options: [{id: 1}]});
  assert.match(res.innerHTML.split('<details')[0], /Per batch/);
  assert.match(res.innerHTML.split('<details')[1], /Haul \/ week/);
});

test('stream repaint preserves expanded details separately for each question and answer', () => {
  const {context, dom, res} = fixture();
  const step = {id: 'area', options: [{id: 1}]};
  context.paint(step);
  dom.details.open = true;
  dom.details.toggle();
  context.results.area[1].totals.systems = 5;
  context.paint(step);
  assert.equal(dom.details.open, true);
  assert.match(res.innerHTML, /Systems<\/span><\/span><span class="metric-v">5/);
  context.paint({id: 'sell', options: [{id: 1}]});
  assert.equal(dom.details.open, false);
  context.paint(step);
  assert.equal(dom.details.open, true);
  dom.details.open = false;
  dom.details.toggle();
  context.paint(step);
  assert.equal(dom.details.open, false);
});

test('a repaint keeps the More figures toggle element, so a click landing mid-repaint still opens it (#381)', () => {
  const {context, dom, res} = fixture();
  const step = {id: 'area', options: [{id: 1}]};
  context.paint(step);
  const toggle = dom.details, figures = dom.figures, more = dom.more;
  assert.equal(dom.builds, 1);
  // Another card streams in, or the same card is re-sent with same_as: nothing on this card changed.
  context.paint(step);
  context.results.area[1] = {...context.results.area[1], same_as: null};
  context.paint(step);
  assert.equal(dom.builds, 1);
  assert.equal(dom.details, toggle);
  // This card's own figures changed: they are updated in place, the toggle stays.
  context.results.area[1] = {...context.results.area[1], mix: 'Updated fictional production',
    totals: {...context.results.area[1].totals, factories: 3}};
  context.paint(step);
  assert.equal(dom.builds, 1);
  assert.equal(dom.details, toggle);
  assert.equal(dom.figures, figures);
  assert.equal(dom.more, more);
  assert.match(res.innerHTML, /Factory planets<\/span><\/span><span class="metric-v">3/);
  assert.match(res.innerHTML, /Updated fictional production/);
  toggle.open = true;
  toggle.toggle();
  context.paint(step);
  assert.equal(dom.details.open, true);
  assert.ok(context.answerDetailsOpen.has(JSON.stringify(['area', 1])));
});

test('an answer that failed and then succeeds gets fresh figures with its details toggle', () => {
  const {context, dom, res} = fixture();
  const step = {id: 'area', options: [{id: 1}]};
  const good = context.results.area[1];
  context.results.area[1] = {error: 'Fictional failure'};
  context.paint(step);
  assert.equal(dom.details, null);
  assert.match(res.innerHTML, /Fictional failure/);
  context.results.area[1] = good;
  context.paint(step);
  assert.ok(dom.details);
  assert.match(res.innerHTML, /Fictional production/);
});

test('stream repaint keeps keyboard focus on a focused details summary without scrolling', () => {
  const {context, summary, dom} = fixture();
  context.paint({id: 'area', options: [{id: 1}]});
  context.document.activeElement = summary;
  context.paint({id: 'sell', options: [{id: 1}]});   // a rebuild: focus is put back
  assert.equal(summary.focused, true);
  summary.focused = undefined;
  const toggle = dom.details;
  context.paint({id: 'sell', options: [{id: 1}]});   // in place: the summary never lost focus
  assert.equal(dom.details, toggle);
  assert.equal(summary.focused, undefined);
});

test('paint does not throw before the hour control is wired (#395)', () => {
  const {context, res} = fixture();
  context.hourControl = null;
  assert.doesNotThrow(() => context.paint({id: 'area', options: [{id: 1}]}));
  assert.match(res.innerHTML, /ISK\/week/);
});

test('comparison widths use trusted individual style properties without HTML style attributes', () => {
  const {context, res, bar} = fixture();
  const step = {id: 'area', options: [{id: 1}]};
  context.paint(step);
  assert.equal(bar.style.width, '100%');
  assert.doesNotMatch(res.innerHTML, /style=/);
  context.value = () => 0;
  context.paint(step);
  assert.equal(bar.style.width, '3%');
  context.value = () => NaN;
  context.paint(step);
  assert.equal(bar.style.width, '3%');
});
