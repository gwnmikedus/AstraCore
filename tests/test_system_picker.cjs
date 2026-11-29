// Home step solar-system autocomplete (#392): combobox keys, ARIA state and stale answers, on a small fake DOM.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const picker = require('../src/astracore/static/js/system-picker.js');

const ROWS = [{name: 'Vexprim', region: 'Far Drift', security: 0.2, kind: 'area', own: true},
  {name: 'Primus', region: 'Outer Reach', security: 0.5, kind: null, own: false},
  {name: 'XR-PRIM', region: 'Far Drift', security: -0.8, kind: 'courier', own: true}];

function element(id) {
  const listeners = {}, attrs = {}, classes = new Set();
  return {
    id, value: '', hidden: false, textContent: '', innerHTML: '', dataset: {}, attrs, classes,
    setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k] ?? null; },
    removeAttribute(k) { delete attrs[k]; },
    classList: {toggle(c, on) { on ? classes.add(c) : classes.delete(c); }},
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    fire(type, event = {}) { const e = {preventDefault() { e.prevented = true; }, ...event}; (listeners[type] || []).forEach(fn => fn(e)); return e; },
  };
}

function setup({search} = {}) {
  const input = element('home-system'), list = element('home-system-list'), status = element('home-system-status');
  // The list's options, rebuilt from innerHTML like the browser would.
  list.querySelectorAll = () => [...list.innerHTML.matchAll(/data-index="(\d+)"/g)].map(m => {
    const li = element(`home-system-list-${m[1]}`);
    li.dataset.index = m[1];
    li.setAttribute = (k, v) => { (list.optionAttrs[m[1]] ||= {})[k] = v; };
    li.classList = {toggle() {}};
    return li;
  });
  list.optionAttrs = {};
  const timers = [], picks = [], queries = [];
  const api = picker.attach(input, list, status, {
    search: search || (async q => { queries.push(q); return ROWS; }),
    onPick: name => picks.push(name),
    setTimer: fn => { timers.push(fn); return timers.length; }, clearTimer: () => {}});
  const type = async value => { input.value = value; input.fire('input'); const fn = timers.pop(); if (fn) await fn(); };
  return {input, list, status, api, type, picks, queries, timers};
}

test('the field is an ARIA combobox that controls a collapsed listbox', () => {
  const {input, list} = setup();
  assert.equal(input.attrs.role, 'combobox');
  assert.equal(input.attrs['aria-autocomplete'], 'list');
  assert.equal(input.attrs['aria-controls'], 'home-system-list');
  assert.equal(input.attrs['aria-expanded'], 'false');
  assert.equal(list.attrs.role, 'listbox');
  assert.equal(list.hidden, true);
});

test('one character asks nothing; two show the server’s order with region and security', async () => {
  const {input, list, status, type, queries, timers} = setup();
  input.value = 'p'; input.fire('input');
  assert.equal(timers.length, 0);
  assert.deepEqual(queries, []);
  await type('pr');
  assert.deepEqual(queries, ['pr']);
  assert.equal(input.attrs['aria-expanded'], 'true');
  assert.equal(list.hidden, false);
  const names = [...list.innerHTML.matchAll(/class="system-name">(.*?)<\/span>/g)].map(m => m[1].replace(/<\/?b>/g, ''));
  assert.deepEqual(names, ['Vexprim', 'Primus', 'XR-PRIM']);
  assert.match(list.innerHTML, /Far Drift · Your area/);
  assert.match(list.innerHTML, /Far Drift · Courier pickup/);
  assert.match(list.innerHTML, /class="system-sec sec-null" aria-label="security -0.8">-0.8</);
  assert.match(list.innerHTML, /role="option" id="home-system-list-0"/);
  assert.match(status.textContent, /^3 systems found/);
});

test('arrows move the active option and wrap; Enter picks it without submitting the form', async () => {
  const {input, type, picks, api} = setup();
  await type('pr');
  assert.equal(input.fire('keydown', {key: 'ArrowDown'}).prevented, true);
  assert.equal(input.attrs['aria-activedescendant'], 'home-system-list-0');
  input.fire('keydown', {key: 'ArrowUp'});
  assert.equal(api.active, 2);
  input.fire('keydown', {key: 'ArrowDown'});
  assert.equal(api.active, 0);
  input.fire('keydown', {key: 'ArrowDown'});
  const enter = input.fire('keydown', {key: 'Enter'});
  assert.equal(enter.prevented, true);
  assert.equal(input.value, 'Primus');
  assert.deepEqual(picks, ['Primus']);
  assert.equal(input.attrs['aria-expanded'], 'false');
  assert.equal(input.attrs['aria-activedescendant'], undefined);
});

test('Enter with no active option lets Continue submit what was typed', async () => {
  const {input, type, picks} = setup();
  await type('Primus');
  const enter = input.fire('keydown', {key: 'Enter'});
  assert.equal(enter.prevented, undefined);
  assert.equal(input.value, 'Primus');
  assert.deepEqual(picks, []);
  assert.equal(input.attrs['aria-expanded'], 'false');
});

test('Escape closes the list and ArrowDown opens it again', async () => {
  const {input, list, type, api} = setup();
  await type('pr');
  assert.equal(input.fire('keydown', {key: 'Escape'}).prevented, true);
  assert.equal(list.hidden, true);
  assert.equal(input.fire('keydown', {key: 'Escape'}).prevented, undefined);   // closed: Escape is the page's
  input.fire('keydown', {key: 'ArrowDown'});
  assert.equal(list.hidden, false);
  assert.equal(api.active, 0);
});

test('a click picks an option; pressing it keeps focus in the field', async () => {
  const {list, input, type, picks} = setup();
  await type('pr');
  assert.equal(list.fire('mousedown').prevented, true);
  list.fire('click', {target: {closest: () => ({dataset: {index: '2'}})}});
  assert.equal(input.value, 'XR-PRIM');
  assert.deepEqual(picks, ['XR-PRIM']);
});

test('an older answer never replaces the list for newer typing', async () => {
  let release;
  const slow = new Promise(resolve => { release = resolve; });
  const answers = {pr: slow, pri: Promise.resolve([ROWS[1]])};
  const {input, list, timers} = setup({search: q => answers[q]});
  input.value = 'pr'; input.fire('input'); const first = timers.pop()();
  input.value = 'pri'; input.fire('input'); await timers.pop()();
  release(ROWS);
  await first;
  assert.equal([...list.innerHTML.matchAll(/role="option"/g)].length, 1);
  assert.match(list.innerHTML, /<b>Pri<\/b>mus/);
});

test('no match says so for screen readers, and a failed search just closes the list', async () => {
  const empty = setup({search: async () => []});
  await empty.type('zz');
  assert.equal(empty.list.hidden, true);
  assert.match(empty.status.textContent, /No matching system/);
  const broken = setup({search: async () => { throw new Error('offline'); }});
  await broken.type('zz');
  assert.equal(broken.input.attrs['aria-expanded'], 'false');
});

test('names are escaped and the typed part is bold', () => {
  assert.equal(picker.highlight('A<b>', 'a'), '<b>A</b>&lt;b&gt;');
  assert.equal(picker.secClass(0.5), 'sec-high');
  assert.equal(picker.secClass(0.1), 'sec-low');
  assert.equal(picker.secClass(0), 'sec-null');
  assert.equal(picker.secText(-1), '-1.0');
});

test('the Home step wires the picker to the stored-data endpoint, and the page loads it', () => {
  const guide = fs.readFileSync('src/astracore/static/js/guide.js', 'utf8');
  assert.match(guide, /AC\.systemPicker\.attach\(\$\('home-system'\), \$\('home-system-list'\), \$\('home-system-status'\)/);
  assert.match(guide, /API \+ '\/home\/systems\?'/);
  const page = fs.readFileSync('src/astracore/modules/pi/templates/pi/guide.html', 'utf8');
  assert.ok(page.indexOf("js/system-picker.js") > 0 && page.indexOf("js/system-picker.js") < page.indexOf("js/guide.js"));
});
