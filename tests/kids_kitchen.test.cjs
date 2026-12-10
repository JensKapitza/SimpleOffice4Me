const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const logic = require('../static/js/kids_kitchen_logic.js');
const source = fs.readFileSync(path.join(__dirname, '../static/js/kids_kitchen_logic.js'), 'utf8');
const domSource = fs.readFileSync(path.join(__dirname, '../static/js/kids_kitchen.js'), 'utf8');

test('levels cover ages 2 to 10 with growing step counts', () => {
  assert.deepEqual(logic.levelIds(), ['2-3', '4-5', '6-7', '8-10']);
  assert.deepEqual(logic.stepsFor('2-3'), ['knob-off']);
  assert.deepEqual(logic.stepsFor('4-5'), ['hot-plate', 'knob-off']);
  assert.deepEqual(logic.stepsFor('6-7'), ['pot-away', 'knob-off', 'check-off']);
  assert.deepEqual(
    logic.stepsFor('8-10'),
    ['knob-off', 'cool-down', 'handles-in', 'fetch-adult'],
  );
  for (const levelId of logic.levelIds()) {
    const steps = logic.stepsFor(levelId);
    assert.ok(steps.length >= 1 && steps.length <= 4, levelId);
    assert.equal(new Set(steps).size, steps.length, `${levelId} has no repeated step`);
  }
});

test('unknown level falls back to the youngest level', () => {
  const game = logic.createGame('not-a-level');
  assert.equal(game.levelId, '2-3');
  assert.deepEqual(game.steps, ['knob-off']);
  assert.equal(logic.expectedStep(game), 'knob-off');
  assert.equal(logic.isStoveOff(game), false);
});

test('the expected step advances and finishes the stove-off state', () => {
  const game = logic.createGame('4-5');
  const first = logic.tap(game, 'hot-plate', 'de');
  assert.equal(first.advanced, true);
  assert.equal(first.done, false);
  assert.match(first.praise, /Gut gesehen/);
  const last = logic.tap(game, 'knob-off', 'de');
  assert.equal(last.advanced, true);
  assert.equal(last.done, true);
  assert.equal(logic.isStoveOff(game), true);
  assert.equal(logic.expectedStep(game), null);
  // A finished game stays finished; nothing more can be tapped.
  assert.equal(logic.tap(game, 'knob-off', 'de').advanced, false);
});

test('any other tap guides back and never advances or counts', () => {
  const game = logic.createGame('6-7');
  const before = JSON.stringify(game);
  const outcome = logic.tap(game, 'knob-off', 'de');
  assert.equal(outcome.advanced, false);
  assert.equal(outcome.done, false);
  assert.equal(outcome.expected, 'pot-away');
  assert.match(outcome.hint, /Schau mal hier/);
  assert.equal(JSON.stringify(game), before, 'game state is unchanged');
  assert.equal('attempts' in game, false);
  assert.equal('score' in game, false);
  // Unknown step ids are ignored the same way.
  assert.equal(logic.tap(game, 'no-such-step', 'en').advanced, false);
  assert.equal(game.index, 0);
});

test('reset restarts the same level from the first step', () => {
  const game = logic.createGame('8-10');
  logic.tap(game, 'knob-off', 'en');
  logic.tap(game, 'cool-down', 'en');
  assert.equal(game.index, 2);
  logic.reset(game);
  assert.equal(game.index, 0);
  assert.equal(game.done, false);
  assert.equal(logic.expectedStep(game), 'knob-off');
});

test('every step has a prompt, praise and guide in German and English', () => {
  for (const stepId of ['hot-plate', 'knob-off', 'pot-away', 'check-off', 'cool-down', 'handles-in', 'fetch-adult']) {
    for (const language of ['de', 'en']) {
      const entry = logic.textFor(stepId, language);
      assert.ok(entry.prompt.length > 5, `${stepId}/${language} prompt`);
      assert.ok(entry.praise.length > 5, `${stepId}/${language} praise`);
      assert.ok(entry.hint.length > 5, `${stepId}/${language} hint`);
    }
  }
});

test('new kitchen code carries no judgement words at all', () => {
  for (const content of [source, domSource]) {
    assert.ok(!content.includes('wrong'), 'no "wrong"');
    assert.ok(!content.includes('Falsch'), 'no "Falsch"');
    assert.ok(!content.includes('😟'), 'no worried face');
    assert.ok(!content.includes('is-wrong'), 'no is-wrong class');
    assert.ok(!content.includes('attempt'), 'no attempt counting');
  }
});
