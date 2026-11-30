// "Nothing pays with the couriers available" (#474): what would help links to its step or to your own couriers.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const guide = readFileSync(path.join(__dirname, '../src/astracore/static/js/guide.js'), 'utf8');
const code = guide.slice(guide.indexOf('function errorHTML(res)'), guide.indexOf('function stepLinks(ids)'));

function load() {
  const context = {esc: s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;'), SETTINGS_URL: '/pi/settings',
    stepNames: () => ({sell: 'Selling', home: 'Home', area: 'Travel range'})};
  vm.createContext(context);
  vm.runInContext(code, context);
  return context;
}

test('the options of a "Nothing pays" result are links, not words in brackets', () => {
  const {errorHTML} = load();
  const html = errorHTML({error: 'plain', error_lead: 'Nothing pays from Fictional home with the couriers available: X.',
    error_help: [{text: 'a home or drop-off nearer a courier pickup', step: 'home'},
                 {text: 'your own courier rates', link: 'own_couriers'}, {text: 'hauling it yourself', step: 'sell'}]});
  assert.equal(html, 'Nothing pays from Fictional home with the couriers available: X. What would help: '
    + '<a href="#" data-step="home">a home or drop-off nearer a courier pickup</a>, '
    + '<a href="/pi/settings#own-couriers">your own courier rates</a>, or '
    + '<a href="#" data-step="sell">hauling it yourself</a>.');
  assert.doesNotMatch(html, /\(Couriers\)|\(Selling\)/);
});

test('other errors stay their escaped text', () => {
  const {errorHTML} = load();
  assert.equal(errorHTML({error: 'No usable area <found>.'}), 'No usable area &lt;found>.');
});
