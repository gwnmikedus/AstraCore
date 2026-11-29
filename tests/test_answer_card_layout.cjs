// Answer cards keep still while another card opens its figures (#380): checked as text, no page is rendered.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');

const css = readFileSync(path.join(__dirname, '../src/astracore/static/css/astracore.css'), 'utf8');
const rule = selector => {
  const at = css.indexOf(`\n${selector} {`);
  assert.ok(at >= 0, `${selector} has a rule`);
  return css.slice(at, css.indexOf('}', at));
};

const plan = readFileSync(path.join(__dirname, '../src/astracore/static/css/plan.css'), 'utf8');
const planRule = selector => {
  const at = plan.indexOf(`\n${selector} {`);
  assert.ok(at >= 0, `${selector} has a rule in plan.css`);
  return plan.slice(at, plan.indexOf('}', at));
};

test('each answer card shares its row\'s tracks, so opening one card\'s figures never moves another card\'s content', () => {
  const card = rule('.page-guide .opt');
  assert.match(card, /display: grid/);
  assert.match(card, /grid-template-rows: subgrid/);
  assert.match(card, /row-gap: 0/);
  // The blurb no longer stretches to push the figures to the bottom of a taller card.
  assert.doesNotMatch(rule('.page-guide .opt .bl'), /flex:/);
  assert.doesNotMatch(css, /\.page-guide \.opt \{[^}]*flex-direction: column/);
});

// #458: every line of a card (ISK, bar, each key figure, "More figures", notes) sits on the same horizontal line as
// in its neighbours: subgrid all the way down, as many key-figure rows as the question's longest list.
test('every figure row of an answer card lines up with the same row in the other cards', () => {
  assert.match(planRule('.page-guide .opt'), /grid-row: span var\(--card-rows\)/);
  for (const [selector, span] of [['.page-guide .opt .res', '--res-rows'], ['.page-guide .opt .answer-figures', '--fig-rows'],
                                  ['.page-guide .opt .answer-figures > .metrics', '--figure-rows']]) {
    const r = planRule(selector);
    assert.match(r, /grid-template-rows: subgrid/, selector);
    assert.match(r, new RegExp(`grid-row: span var\\(${span}\\)`), selector);
  }
  // Size containment on a card or its figures silently turns the subgrid off (it did once): never there.
  for (const sheet of [css, plan])
    assert.doesNotMatch(sheet, /\.opt(?: \.res| \.answer-figures)?\s*\{[^}]*(container(-type)?:)/);
  const js = readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
  for (const v of ['--figure-rows', '--fig-rows', '--res-rows', '--card-rows']) assert.ok(js.includes(`'${v}'`), v);
});

test('an answer card has four in-flow rows: icon, name, blurb, figures', () => {
  const js = readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
  const card = js.slice(js.indexOf('<div class="opt"'), js.indexOf("`).join('')}</div>", js.indexOf('<div class="opt"')));
  const rows = ['class="ic-wrap"', 'class="nm"', 'class="bl"', 'class="res"'];
  for (const row of rows) assert.ok(card.includes(row), row);
  assert.match(card, /<div class="badges">/);
  assert.match(css, /\.page-guide \.opt \.badges \{ position: absolute;/);
});

// #458: a note several cards would repeat word for word is said once, under the cards.
test('a note every card shares is said once under the cards, a card\'s own note stays on it', () => {
  const vm = require('node:vm');
  const js = readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
  const at = js.indexOf('function sharedNotes(');
  const ctx = {esc: String, optOf: (step, id) => step.options.find(o => o.id === id)};
  vm.createContext(ctx);
  vm.runInContext(js.slice(at, js.indexOf('\n}\n', at) + 3), ctx);
  const step = {options: [{id: 1, label: 'Every day'}, {id: 2, label: 'Every 2 days'}, {id: 3, label: 'Once a week'}]};
  const same = '<p class="help-line not-suggested">Not suggested: it sells into regional buy orders.</p>';
  const cards = new Map([[1, {notes: [same]}], [2, {notes: [same, '<div>own</div>']}], [3, {notes: [same]}]]);
  const all = ctx.sharedNotes(step, cards, true);
  assert.ok(all.ids.has(same) && !all.ids.has('<div>own</div>'));
  assert.equal((all.html.match(/regional buy orders/g) || []).length, 1);
  assert.match(all.html, /No answer is suggested here: each one sells into regional buy orders/);
  cards.set(3, {notes: []});
  assert.match(ctx.sharedNotes(step, cards, true).html, /Not suggested for Every day, Every 2 days: it sells/);
});
