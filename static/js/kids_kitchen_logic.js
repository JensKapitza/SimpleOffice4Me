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
    'fetch-adult': {
      de: 'Am echten Herd: Bleib auf Abstand und hol einen Erwachsenen.',
      en: 'At a real stove: Keep back and get a grown-up.',
      praiseDe: 'Gut, du hast Hilfe geholt.',
      praiseEn: 'Well done, you got help.',
      hintDe: 'Schau mal hier: Hol zuerst einen Erwachsenen.',
      hintEn: 'Look here: Get a grown-up first.',
    },
    'measure': {
      de: 'Miss im Spiel die Temperatur des Kochwassers mit dem Temperaturfühler. Echte Töpfe und Platten nicht anfassen.',
      en: 'In the game, use the temperature probe to measure the cooking water. Do not touch real pots or burners.',
      praiseDe: 'Etwa 100 Grad! Das Wasser kocht. Darin kann ein Erwachsener ein Ei kochen.',
      praiseEn: 'About 100 degrees Celsius! The water is boiling. A grown-up can cook an egg in it.',
      hintDe: 'Schau mal hier: Nimm den Temperaturfühler im Spiel.',
      hintEn: 'Look here: Use the temperature probe in the game.',
    },
    'knob-off': {
      de: 'Tippe im Spiel auf den Knopf. Der Erwachsene schaltet den Herd aus. Der Strich zeigt auf die Null oben. Die Platte bleibt noch heiß.',
      en: 'Tap the game button. The grown-up switches the stove off. The line points to the 0 at the top. The burner stays hot.',
      praiseDe: 'Der Spielherd ist aus. Die Platte hat noch Restwärme.',
      praiseEn: 'The game stove is off. The burner is still hot.',
      hintDe: 'Schau mal hier: Der Erwachsene schaltet den Spielherd aus.',
      hintEn: 'Look here: The grown-up switches off the game stove.',
    },
    'cool-down': {
      de: 'Im Spiel ist Zeit vergangen. Lass den Erwachsenen die Platte prüfen. In echt bleiben Hände weg.',
      en: 'Time has passed in the game. Let the grown-up check the burner. In real life, keep your hands off.',
      praiseDe: 'Die Platte ist jetzt nur im Spiel abgekühlt. In echt prüft das ein Erwachsener.',
      praiseEn: 'The burner has cooled only in the game. In real life a grown-up checks it.',
      hintDe: 'Schau mal hier: Lass den Erwachsenen die Spielplatte prüfen.',
      hintEn: 'Look here: Let the grown-up check the game burner.',
    },
  };

  // One game, four age levels. Younger children get fewer steps and a
  // single clear target; older children get the full, realistic sequence.
  // Ages are labels, not gates: any child may pick any level.
  const LEVELS = {
    '2-3': {ageDe: '2 bis 3 Jahre', ageEn: 'ages 2 to 3', steps: ['fetch-adult']},
    '4-5': {ageDe: '4 bis 5 Jahre', ageEn: 'ages 4 to 5', steps: ['fetch-adult', 'measure']},
    '6-7': {ageDe: '6 bis 7 Jahre', ageEn: 'ages 6 to 7', steps: ['fetch-adult', 'measure', 'knob-off']},
    '8-10': {
      ageDe: '8 bis 10 Jahre',
      ageEn: 'ages 8 to 10',
      steps: ['fetch-adult', 'measure', 'knob-off', 'cool-down'],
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

  function completed(game, step) {
    return Boolean(game && game.steps.slice(0, game.index).includes(step));
  }

  function isStoveOff(game) { return completed(game, 'knob-off'); }
  function isPlateCool(game) { return completed(game, 'cool-down'); }

  const api = {
    LEVELS, STEP_TEXTS, levelIds, stepsFor, createGame,
    expectedStep, textFor, tap, reset, isStoveOff, isPlateCool,
  };
  scope.SimpleOfficeKidsKitchen = api;
  if (typeof module === 'object' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
