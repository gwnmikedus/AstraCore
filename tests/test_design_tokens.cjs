// Design tokens (#317): sizes, layers and colours come from the token blocks, checked as text.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');

const read = file => readFileSync(path.join(__dirname, '..', 'src/astracore/static/css', file), 'utf8');
const strip = css => css.replace(/\/\*[\s\S]*?\*\//g, '');
// The film stage (a scaled 1920×1080 scene) and print use their own units on purpose.
const SHEETS = ['astracore.css', 'orbital-command.css', 'community.css', 'logbook.css', 'money-slider.css', 'plan.css',
                'quick-feedback.css', 'layout.css'];
const css = read('astracore.css');

test('every font size is a step of the type scale', () => {
  for (const sheet of SHEETS) {
    const body = strip(read(sheet));
    assert.doesNotMatch(body, /font-size:\s*[\d.]+(px|rem)\b/, `${sheet}: font-size literal`);
    assert.doesNotMatch(body, /font:\s*(\d{3}\s+)?\d+px/, `${sheet}: font shorthand with a px size`);
  }
  for (const step of ['4xs', '3xs', '2xs', 'xs', 'sm', 'md', 'base', 'lg', 'xl', '2xl', '3xl', '4xl', '5xl', '6xl', '7xl', '8xl', '9xl'])
    assert.match(css, new RegExp(`--fs-${step}: \\d+px;`), `--fs-${step} defined`);
});

test('page-level stacking uses the named z-index layers', () => {
  for (const sheet of SHEETS) {
    for (const m of strip(read(sheet)).matchAll(/z-index:\s*(-?\d+)/g))
      assert.ok(Math.abs(Number(m[1])) <= 6 || sheet === 'orbital-command.css' && m[1] === '60',
        `${sheet}: z-index ${m[1]} should be a --z-* layer (only small values local to an isolated block stay literal)`);
  }
  for (const layer of ['header', 'menu', 'feedback', 'popover', 'toast', 'skip']) assert.match(css, new RegExp(`--z-${layer}: \\d+;`));
});

test('no colour literals outside the token blocks', () => {
  for (const sheet of SHEETS) {
    let body = strip(read(sheet)).replace(/url\([^)]*\)/g, '');
    if (sheet === 'astracore.css') body = body.replace(/^[^{]*:root[^{]*\{[^}]*\}/gm, '');
    // mask-image alpha stops (#000) are shapes, not colours
    const literals = (body.match(/#[0-9a-f]{3,8}\b/gi) || []).filter(h => h !== '#000');
    assert.deepEqual(literals, [], `${sheet}: colour literals`);
  }
});

test('--ink-faint passes WCAG AA for small text in both themes', () => {
  const lum = hex => {
    const c = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2];
  };
  const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + .05) / (y + .05); };
  const block = sel => { const at = css.indexOf(`${sel} {`); return css.slice(at, css.indexOf('\n}', at)); };
  const token = (b, name) => b.match(new RegExp(`${name}: (#[0-9a-f]{6})`))[1];
  for (const sel of [':root[data-theme="dark"]', ':root[data-theme="light"]']) {
    const b = block(sel);
    for (const ground of ['--void', '--hull']) {
      const r = ratio(token(b, '--ink-faint'), token(b, ground));
      assert.ok(r >= 4.5, `${sel} --ink-faint on ${ground}: ${r.toFixed(2)}:1`);
    }
  }
});
