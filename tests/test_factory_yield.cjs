const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync('src/astracore/static/js/plan-render.js', 'utf8');
const context = {AC: {icon: () => '', helpFor: () => ''}, HELP: {}, GLOSSARY: '', num: String};
vm.createContext(context);
vm.runInContext(source.slice(source.indexOf('function planUsesExtraction('), source.indexOf('// The 0.5×')), context);

test('factory-only result shows relevant assumptions without extractor calibration', () => {
  const result = {totals: {miners: 0, factories: 3}, yield: {head_yield: 9000, calibrated: false}};
  const html = context.yieldHeadline(result);
  assert.match(html, /Factory inputs and restocking/);
  assert.match(html, /working capital/);
  assert.match(html, /transport assumptions/);
  assert.doesNotMatch(html, /Yield is an estimate|Build 2–3|yieldband|real extractors/);
  assert.match(context.yieldHeadline({colonies: [{kind: 'factory'}]}), /Factory inputs/);
  assert.equal(context.yieldHeadline({totals: {miners: 0, factories: 0}}), '');
});

test('miner and mixed results keep their calibration guidance', () => {
  for (const colonies of [[{kind: 'miner'}], [{kind: 'miner'}, {kind: 'factory'}]]) {
    assert.match(context.yieldHeadline({colonies, yield: {head_yield: 9000}}), /Build 2–3 colonies/);
  }
  assert.equal(context.yieldHeadline({totals: {miners: 1}, yield: {head_yield: 9000, calibrated: true}}), '');
});
