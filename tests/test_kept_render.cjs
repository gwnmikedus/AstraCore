// Products you use yourself (#509) on the plan result: what is kept, and the income check's line for it.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const src = readFileSync('src/astracore/static/js/plan-render.js', 'utf8');
const slice = (from, to) => src.slice(src.indexOf(from), src.indexOf(to));

function render(fn, res) {
  const context = {esc: String, isk: v => `${Math.round(v / 1e6)}M`, num: v => String(Math.round(v)),
    AC: {eveImg: () => ''}};
  vm.createContext(context);
  vm.runInContext(slice('function keptHTML(res)', 'function boughtHTML(res)') +
                  slice('function incomeCheckHTML(res)', '// Say it once (#368)') + `;this.out = ${fn}(RES);`,
                  Object.assign(context, {RES: res}));
  return context.out;
}

test('kept products are listed with what buying them would cost', () => {
  const html = render('keptHTML', {totals: {kept_isk_per_day: 8.5e6},
    kept: [{item: 'Polyaramids', tier: 2, units_per_week: 3000, isk_per_unit: 19925.5, isk_per_day: 8.5e6}]});
  assert.match(html, /Kept for your industry <span class="muted">· 9M\/day/);
  assert.match(html, /<td>Polyaramids <span class="muted">P2<\/span><\/td><td>3000<\/td>/);
  assert.equal(render('keptHTML', {totals: {}, kept: []}), '');
});

test('the income check says the kept part is never paid out', () => {
  const html = render('incomeCheckHTML', {income_check: {paid: 13.5e6, plan: 20e6, customs: 2e6, inputs: 0, held: 0,
    kept: 8.5e6, other: 0}});
  assert.match(html, /9M ISK\/day is what you use yourself, counted at what buying it would cost you, never paid out/);
});
