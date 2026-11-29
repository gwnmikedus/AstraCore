// The Selling step's buyback answer and form (#430): named after the pilot's own buyback, offered once one is entered.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const flow = require('../src/astracore/static/js/guide-flow.js');

const read = rel => readFileSync(path.join(__dirname, '..', 'src', 'astracore', rel), 'utf8');
const OWN = {id: 'own', own: true, name: 'Fictional Alliance Buyback', location: 'Fictional-1',
  rates: '92% of Jita buy for P2–P4, 85% for P1', home_only: false};

test('the buyback answer names the buyback, its terms and where it is', () => {
  const o = flow.buybackOption(OWN);
  assert.equal(o.label, 'Sell to Fictional Alliance Buyback');
  assert.equal(o.blurb, '92% of Jita buy for P2–P4, 85% for P1 at Fictional-1. Confirm you may use it and what it accepts. The trip there isn’t priced.');
  const here = flow.buybackOption({...OWN, location: ''});
  assert.equal(here.blurb, '92% of Jita buy for P2–P4, 85% for P1. Confirm you may use it and what it accepts.');
  assert.equal(flow.buybackOption(false), null);
  assert.equal(flow.buybackOption({name: ''}), null);
});

test('the form summary says what is set now', () => {
  assert.equal(flow.buybackSummary(OWN), 'Fictional Alliance Buyback: 92% of Jita buy for P2–P4, 85% for P1, at Fictional-1');
  assert.equal(flow.buybackSummary(false), 'None yet: add yours to compare it');
});

test('market access names the buyback instead of a generic corp buyback', () => {
  const access = flow.marketAccess({local: true, buyback: OWN}, {home: 'Fictional-2', homeMarket: 'Fictional Region'});
  assert.equal(access.summary, 'Market access from Fictional-2: home market (Fictional Region) and Fictional Alliance Buyback only.');
  assert.match(access.why, /valued at your home market \(Fictional Region\) and Fictional Alliance Buyback only/);
});

test('the Selling step offers the form, saves through the buyback API and shows the named answer', () => {
  const guide = read('static/js/guide.js');
  assert.match(guide, /\$\{buybackHTML\(step\)\}/);
  assert.match(guide, /AC\.post\(API \+ '\/buyback', body\)/);
  assert.match(guide, /FLOW\.buybackOption\(SELL_COVERAGE\.buyback\)/);
  assert.doesNotMatch(guide, /Supported corp \/ alliance buyback/);
  assert.doesNotMatch(read('modules/pi/templates/pi/operate.html'), /United East-Indian Compagnie/);
});
