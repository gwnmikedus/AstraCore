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

test('each answer card shares its row\'s tracks, so opening one card\'s figures never moves another card\'s content', () => {
  const card = rule('.page-guide .opt');
  assert.match(card, /display: grid/);
  assert.match(card, /grid-template-rows: subgrid/);
  assert.match(card, /grid-row: span 4/);          // icon, name, blurb, figures (the badges are positioned)
  assert.match(card, /row-gap: 0/);
  // The blurb no longer stretches to push the figures to the bottom of a taller card.
  assert.doesNotMatch(rule('.page-guide .opt .bl'), /flex:/);
  assert.doesNotMatch(css, /\.page-guide \.opt \{[^}]*flex-direction: column/);
});

test('an answer card has four in-flow rows: icon, name, blurb, figures', () => {
  const js = readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
  const card = js.slice(js.indexOf('<div class="opt"'), js.indexOf("`).join('')}</div>", js.indexOf('<div class="opt"')));
  const rows = ['class="ic-wrap"', 'class="nm"', 'class="bl"', 'class="res"'];
  for (const row of rows) assert.ok(card.includes(row), row);
  assert.match(card, /<div class="badges">/);
  assert.match(css, /\.page-guide \.opt \.badges \{ position: absolute;/);
});
