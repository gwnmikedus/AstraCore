// Motion and loading (#319): cheap animations, page transitions, deferred scripts, light share images. Checked as text.
const assert = require('node:assert/strict');
const {readFileSync, statSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');

const root = path.join(__dirname, '..', 'src/astracore');
const read = file => readFileSync(path.join(root, file), 'utf8');
const css = read('static/css/astracore.css');
const base = read('templates/base.html').replace(/\{#[\s\S]*?#\}/g, '');
const head = base.slice(0, base.indexOf('</head>'));

test('animations move only transform and opacity', () => {
  // the hero copy and the tour's factory frames once animated blur, mask-position and border-color
  for (const name of ['hero-copy-in', 'hero-copy-out', 'tour-refining', 'tour-assembling']) {
    const body = css.match(new RegExp(`@keyframes ${name} \\{(.*)\\}`))[1];
    assert.doesNotMatch(body, /filter|mask-position|border-color|box-shadow/, `@keyframes ${name}`);
  }
  assert.doesNotMatch(css, /transition:[^;}]*box-shadow/, 'no box-shadow transitions');
});

test('pages cross-fade between each other, never under reduced motion', () => {
  assert.match(css, /@media \(prefers-reduced-motion: no-preference\) \{\s*@view-transition \{ navigation: auto;/);
  assert.doesNotMatch(css.replace(/@media \(prefers-reduced-motion: no-preference\) \{\s*@view-transition[^}]*\}/, ''), /@view-transition/);
  assert.match(css, /details::details-content \{ block-size: 0; overflow: clip;/);
  assert.match(css, /@supports \(interpolate-size: allow-keywords\)/, 'smooth disclosure only where the browser can animate to auto');
});

test('head scripts are deferred and the heading font is preloaded', () => {
  for (const [tag] of head.matchAll(/<script src=[^>]*>/g)) assert.match(tag, / defer>$/, tag);
  assert.doesNotMatch(base, /eve-images\.js/, 'eve-images.js loads only on the plan pages');
  for (const page of ['modules/pi/templates/pi/guide.html', 'modules/pi/templates/pi/planner.html']) {
    const html = read(page);
    assert.match(html, /js\/eve-images\.js'\) \}\}" defer><\/script>\n<script src="\{\{ asset\('js\/plan-render\.js/, page);
    for (const [tag] of html.matchAll(/<script src=[^>]*>/g)) assert.match(tag, / defer>$/, `${page}: ${tag}`);
  }
  assert.match(head, /<link rel="preload" href="\{\{ asset\('fonts\/barlow-condensed-600\.woff2'\) \}\}" as="font" type="font\/woff2" crossorigin>/);
});

test('share images are light JPEGs', () => {
  for (const img of ['img/share-card.jpg', 'img/brand/orbital-command/pi-og.jpg']) {
    assert.match(base, new RegExp(img.replace(/[./]/g, '\\$&')));
    assert.ok(statSync(path.join(root, 'static', img)).size < 200_000, `${img} stays under 200 KB`);
  }
  assert.match(base, /<meta property="og:image:type" content="image\/jpeg">/);
});
