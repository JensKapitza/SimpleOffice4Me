const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const logic = require('../static/js/kids_kitchen_logic.js');
const source = fs.readFileSync(path.join(__dirname, '../static/js/kids_kitchen_logic.js'), 'utf8');
const domSource = fs.readFileSync(path.join(__dirname, '../static/js/kids_kitchen.js'), 'utf8');

test('levels cover ages 2 to 10 with growing step counts', () => {
  assert.deepEqual(logic.levelIds(), ['2-3', '4-5', '6-7', '8-10']);
  assert.deepEqual(logic.stepsFor('2-3'), ['fetch-adult']);
  assert.deepEqual(logic.stepsFor('4-5'), ['fetch-adult', 'measure']);
  assert.deepEqual(logic.stepsFor('6-7'), ['fetch-adult', 'measure', 'knob-off']);
  assert.deepEqual(
    logic.stepsFor('8-10'),
    ['fetch-adult', 'measure', 'knob-off', 'cool-down'],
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
  assert.deepEqual(game.steps, ['fetch-adult']);
  assert.equal(logic.expectedStep(game), 'fetch-adult');
  assert.equal(logic.isStoveOff(game), false);
});

test('every age must get help first; switching off does not cool the burner', () => {
  for (const id of logic.levelIds()) {
    const game = logic.createGame(id);
    for (const step of ['measure', 'knob-off', 'cool-down', 'pot-away', 'handles-in']) {
      assert.equal(logic.tap(game, step, 'de').advanced, false);
    }
    assert.equal(logic.tap(game, 'fetch-adult', 'de').advanced, true);
    assert.equal(logic.isStoveOff(game), false);
    assert.equal(logic.isPlateCool(game), false);
  }
  const game = logic.createGame('8-10');
  logic.tap(game, 'fetch-adult', 'de');
  assert.match(logic.tap(game, 'measure', 'de').praise, /100 Grad/);
  assert.equal(logic.tap(game, 'knob-off', 'de').done, false);
  assert.equal(logic.isStoveOff(game), true);
  assert.equal(logic.isPlateCool(game), false);
  assert.equal(logic.tap(game, 'cool-down', 'de').done, true);
  assert.equal(logic.isPlateCool(game), true);
});

test('any other tap guides back and never advances or counts', () => {
  const game = logic.createGame('6-7');
  const before = JSON.stringify(game);
  const outcome = logic.tap(game, 'knob-off', 'de');
  assert.equal(outcome.advanced, false);
  assert.equal(outcome.done, false);
  assert.equal(outcome.expected, 'fetch-adult');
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
  logic.tap(game, 'fetch-adult', 'en');
  logic.tap(game, 'measure', 'en');
  assert.equal(game.index, 2);
  logic.reset(game);
  assert.equal(game.index, 0);
  assert.equal(game.done, false);
  assert.equal(logic.expectedStep(game), 'fetch-adult');
});

test('every step has a prompt, praise and guide in German and English', () => {
  for (const stepId of ['fetch-adult', 'measure', 'knob-off', 'cool-down']) {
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

test('one speech controller follows active kitchen card without extra synthesis', () => {
  const vm = require('node:vm');
  const events = [];
  function element(dataset = {}) {
    const handlers = {};
    return {
      dataset, hidden:false, textContent:'', parentElement:null,
      classList:{add(){},remove(){},toggle(){}},
      addEventListener(type, fn){ handlers[type] = fn; },
      click(){ handlers.click?.({currentTarget:this}); },
      focus(){events.push(['focus',this]);}, scrollIntoView(){}, setAttribute(){},
      appendChild(child){ child.parentElement=this; events.push(['move',this]); },
    };
  }
  const controls = element(), speech = element(), setupSlot = element(), playSlot = element(), resultSlot = element();
  controls.parentElement = setupSlot;
  const setup=element(),play=element(),result=element(),help=element({step:'fetch-adult'}),level=element({level:'2-3'}),
    back=element(),resultBack=element(),playAgain=element(),repeat=element(),resultTitle=element(),title=element();
  const map = new Map([
    ['[data-kids-kitchen]',null],['[data-setup]',setup],['[data-play]',play],['[data-result]',result],
    ['[data-prompt]',element()],['[data-level="2-3"]',level],['[data-step="fetch-adult"]',help],
    ['[data-title]',title],['[data-result-title]',resultTitle],['[data-repeat]',repeat],['[data-back]',back],
    ['[data-play-again]',playAgain],['[data-result-back]',resultBack],['[data-speech-status]',speech],
    ['[data-kitchen-speech-controls]',controls],['[data-kitchen-speech-slot="setup"]',setupSlot],
    ['[data-kitchen-speech-slot="play"]',playSlot],['[data-kitchen-speech-slot="result"]',resultSlot],
  ]);
  const root={dataset:{language:'de'},querySelector:s=>map.get(s)||null,
    querySelectorAll:s=>s==='[data-level]'?[level]:s==='[data-step]'?[help]:[]};
  const spoken=[]; let stopped=0;
  vm.runInNewContext(domSource,{document:{querySelector:()=>root},window:{SimpleOfficeKidsKitchen:logic,
    KidsShared:{speak:(value,language,status)=>spoken.push({value,language,status,slot:controls.parentElement}),stopAudio:()=>{stopped++;}}}});
  level.click();
  assert.equal(controls.parentElement,playSlot);
  assert.equal(spoken.length,1);
  assert.equal(spoken[0].status,speech);
  assert.equal(spoken[0].slot,playSlot);
  assert.ok(events.some(e=>e[0]==='focus' && e[1]===help));
  help.click();
  assert.equal(controls.parentElement,resultSlot);
  assert.equal(spoken.length,2);
  assert.equal(spoken[1].status,speech);
  assert.equal(spoken[1].slot,resultSlot);
  assert.ok(events.some(e=>e[0]==='focus' && e[1]===resultTitle));
  resultBack.click();
  assert.equal(controls.parentElement,setupSlot);
  assert.equal(spoken.length,2);
  assert.equal(stopped,1);
  assert.deepEqual(events.at(-1),['focus',level]);
  level.click();
  back.click();
  assert.equal(controls.parentElement,setupSlot);
  assert.equal(spoken.length,3);
  assert.equal(stopped,2);
  assert.deepEqual(events.at(-1),['focus',level]);
});
