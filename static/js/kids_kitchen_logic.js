/* Kitchen safety for kids: switch the stove off, step by step.
   Pure logic, no DOM dependency: the page wires buttons to `tap()`.
   Positive-only by design: a tap that is not the expected step never
   advances the game, never counts anything and never marks a choice.
   It only guides back to the expected step with a friendly hint. */
((scope) => {
  'use strict';

  // Step ids are the stable contract between the template buttons
  // (data-step), the praise texts and the tests. Keep them short and
  // free of any judgement words: there is no "bad" step in this game.
  const STEP_TEXTS = {
    'hot-plate': {
      de: 'Schau: Diese Platte ist heiß und glüht.',
      en: 'Look: this plate is hot and glowing.',
      praiseDe: 'Gut gesehen, die Platte ist heiß.',
      praiseEn: 'Well spotted, that plate is hot.',
      hintDe: 'Schau mal hier: Die Platte, die glüht.',
      hintEn: 'Look here: the plate that is glowing.',
    },
    'knob-off': {
      de: 'Dreh den Knopf auf 0. Dann ist der Herd aus.',
      en: 'Turn the knob to 0. Then the stove is off.',
      praiseDe: 'Super, der Herd ist aus.',
      praiseEn: 'Great, the stove is off.',
      hintDe: 'Schau mal hier: Der Knopf gehört auf 0.',
      hintEn: 'Look here: the knob goes to 0.',
    },
    'pot-away': {
      de: 'Stell den Topf an einen sicheren Platz.',
      en: 'Move the pot to a safe place.',
      praiseDe: 'Gut, der Topf steht sicher.',
      praiseEn: 'Good, the pot is in a safe place.',
      hintDe: 'Schau mal hier: Der Topf braucht einen sicheren Platz.',
      hintEn: 'Look here: the pot needs a safe place.',
    },
    'check-off': {
      de: 'Prüfe: Leuchtet noch etwas? Ist alles auf 0?',
      en: 'Check: is anything still lit? Is everything at 0?',
      praiseDe: 'Gut geprüft, alles ist aus.',
      praiseEn: 'Well checked, everything is off.',
      hintDe: 'Schau mal hier: Prüfe, ob alles auf 0 steht.',
      hintEn: 'Look here: check that everything is at 0.',
    },
    'cool-down': {
      de: 'Die Platte kühlt jetzt ab. Warte einen Moment und fasse sie nicht an.',
      en: 'The plate is cooling down now. Wait a moment and do not touch it.',
      praiseDe: 'Gut gewartet, die Platte kühlt ab.',
      praiseEn: 'Well waited, the plate is cooling down.',
      hintDe: 'Schau mal hier: Die Platte braucht Zeit zum Abkühlen.',
      hintEn: 'Look here: the plate needs time to cool down.',
    },
    'handles-in': {
      de: 'Dreh die Topfgriffe nach innen, damit niemand dagegen stößt.',
      en: 'Turn the pot handles inward so nobody bumps into them.',
      praiseDe: 'Gut, die Griffe zeigen nach innen.',
      praiseEn: 'Good, the handles point inward.',
      hintDe: 'Schau mal hier: Die Griffe gehören nach innen.',
      hintEn: 'Look here: the handles point inward.',
    },
    'fetch-adult': {
      de: 'Hol einen Erwachsenen dazu, wenn etwas heiß ist.',
      en: 'Fetch a grown-up when something is hot.',
      praiseDe: 'Gut, du hast einen Erwachsenen geholt.',
      praiseEn: 'Good, you fetched a grown-up.',
      hintDe: 'Schau mal hier: Ein Erwachsener hilft dir.',
      hintEn: 'Look here: a grown-up helps you.',
    },
  };

  // One game, four age levels. Younger children get fewer steps and a
  // single clear target; older children get the full, realistic sequence.
  // Ages are labels, not gates: any child may pick any level.
  const LEVELS = {
    '2-3': {ageDe: '2 bis 3 Jahre', ageEn: 'ages 2 to 3', steps: ['knob-off']},
    '4-5': {ageDe: '4 bis 5 Jahre', ageEn: 'ages 4 to 5', steps: ['hot-plate', 'knob-off']},
    '6-7': {ageDe: '6 bis 7 Jahre', ageEn: 'ages 6 to 7', steps: ['pot-away', 'knob-off', 'check-off']},
    '8-10': {
      ageDe: '8 bis 10 Jahre',
      ageEn: 'ages 8 to 10',
      steps: ['knob-off', 'cool-down', 'handles-in', 'fetch-adult'],
    },
  };

  function levelIds() { return Object.keys(LEVELS); }

  function stepsFor(levelId) {
    const level = LEVELS[levelId] || LEVELS['2-3'];
    return [...level.steps];
  }

  function createGame(levelId) {
    const safeLevel = LEVELS[levelId] ? levelId : '2-3';
    return {levelId: safeLevel, steps: stepsFor(safeLevel), index: 0, done: false};
  }

  function expectedStep(game) {
    if (!game || game.done) return null;
    return game.steps[game.index] || null;
  }

  function textFor(stepId, language) {
    const entry = STEP_TEXTS[stepId];
    if (!entry) return {prompt: '', praise: '', hint: ''};
    const english = String(language || 'de').toLowerCase().startsWith('en');
    return {
      prompt: english ? entry.en : entry.de,
      praise: english ? entry.praiseEn : entry.praiseDe,
      hint: english ? entry.hintEn : entry.hintDe,
    };
  }

  // The only way forward is the expected step. Every other tap leaves the
  // game exactly where it was and returns a friendly guide to the target.
  // Nothing is counted, nothing is marked, nothing is lost.
  function tap(game, stepId, language) {
    if (!game || game.done) return {advanced: false, done: Boolean(game && game.done), hint: ''};
    const expected = expectedStep(game);
    if (stepId !== expected) {
      const guide = textFor(expected, language);
      return {advanced: false, done: false, hint: guide.hint, expected};
    }
    const praise = textFor(expected, language).praise;
    game.index += 1;
    if (game.index >= game.steps.length) game.done = true;
    const next = expectedStep(game);
    return {
      advanced: true,
      done: game.done,
      praise,
      expected: next,
      hint: next ? textFor(next, language).prompt : '',
    };
  }

  function reset(game) {
    if (!game) return createGame('2-3');
    const fresh = createGame(game.levelId);
    game.steps = fresh.steps;
    game.index = 0;
    game.done = false;
    return game;
  }

  function isStoveOff(game) { return Boolean(game && game.done); }

  const api = {
    LEVELS, STEP_TEXTS, levelIds, stepsFor, createGame,
    expectedStep, textFor, tap, reset, isStoveOff,
  };
  scope.SimpleOfficeKidsKitchen = api;
  if (typeof module === 'object' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
