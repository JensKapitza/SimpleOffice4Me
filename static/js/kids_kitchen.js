/* Kitchen safety page: wires the stove buttons to the pure logic in
   kids_kitchen_logic.js and speaks every prompt and praise aloud.
   Positive-only: the page never shows a judgement, never counts taps
   and never marks a button as a mistake. A tap on anything else only
   makes the expected target glow and repeats its friendly guide. */
(() => {
  'use strict';

  const root = document.querySelector('[data-kids-kitchen]');
  if (!root) return;
  const logic = window.SimpleOfficeKidsKitchen;
  if (!logic) return;

  const configElement = root.querySelector('#kids-kitchen-config');
  const config = configElement ? JSON.parse(configElement.textContent || '{}') : {};
  const language = root.dataset.language || 'de';
  const english = language === 'en';
  const text = (de, en) => (english ? en : de);

  const setup = root.querySelector('[data-setup]');
  const play = root.querySelector('[data-play]');
  const result = root.querySelector('[data-result]');
  const promptElement = root.querySelector('[data-prompt]');
  const praiseElement = root.querySelector('[data-praise]');
  const progressElement = root.querySelector('[data-progress]');
  const titleElement = root.querySelector('[data-title]');
  const repeatButton = root.querySelector('[data-repeat]');
  const backButton = root.querySelector('[data-back]');
  const playAgainButton = root.querySelector('[data-play-again]');
  const resultBackButton = root.querySelector('[data-result-back]');
  const resultTitle = root.querySelector('[data-result-title]');
  const resultCopy = root.querySelector('[data-result-copy]');
  const stove = root.querySelector('[data-stove]');
  const pot = root.querySelector('[data-pot]');
  const hotPlate = root.querySelector('[data-hot-plate]');

  let game = null;

  function speak(value) {
    if (window.KidsShared) {
      window.KidsShared.speak(value, language, root.querySelector('[data-speech-status]'));
    }
  }

  function clearGlow() {
    root.querySelectorAll('.is-next').forEach((element) => element.classList.remove('is-next'));
  }

  function glowExpected() {
    clearGlow();
    const expected = logic.expectedStep(game);
    if (!expected || !game || game.done) return;
    const target = root.querySelector(`[data-step="${expected}"]`);
    if (target) target.classList.add('is-next');
  }

  function showStep() {
    if (!game) return;
    const expected = logic.expectedStep(game);
    if (!expected) return;
    const stepText = logic.textFor(expected, language);
    if (promptElement) promptElement.textContent = stepText.prompt;
    if (progressElement) {
      progressElement.textContent = text(
        `Schritt ${game.index + 1} von ${game.steps.length}`,
        `Step ${game.index + 1} of ${game.steps.length}`,
      );
    }
    glowExpected();
    speak(stepText.prompt);
  }

  function showDone() {
    if (!game) return;
    if (play) play.hidden = true;
    if (result) result.hidden = false;
    if (resultTitle) {
      resultTitle.textContent = text('Der Herd ist aus. Gut gemacht!', 'The stove is off. Well done!');
    }
    if (resultCopy) {
      resultCopy.textContent = text(
        'Du hast alles richtig gemacht. Der Herd ist aus und die Platte kühlt ab.',
        'You did everything right. The stove is off and the plate is cooling down.',
      );
    }
    if (stove) stove.classList.add('is-off');
    if (resultTitle) resultTitle.focus();
    speak(text('Der Herd ist aus. Gut gemacht!', 'The stove is off. Well done!'));
  }

  function start(levelId) {
    game = logic.createGame(levelId);
    if (praiseElement) praiseElement.textContent = '';
    if (setup) setup.hidden = true;
    if (result) result.hidden = true;
    if (play) play.hidden = false;
    if (stove) stove.classList.remove('is-off');
    if (pot) pot.classList.remove('is-away');
    if (hotPlate) hotPlate.classList.remove('is-cool');
    if (titleElement) {
      const level = (config.levels || {})[game.levelId] || {};
      titleElement.textContent = text(
        `Sicher in der Küche · ${level.ageDe || ''}`,
        `Safe in the kitchen · ${level.ageEn || ''}`,
      );
    }
    showStep();
    if (titleElement) titleElement.focus();
  }

  function onTap(event) {
    const button = event.currentTarget;
    if (!game || game.done) return;
    const outcome = logic.tap(game, button.dataset.step, language);
    if (outcome.advanced) {
      if (praiseElement) praiseElement.textContent = outcome.praise || '';
      if (button.dataset.step === 'pot-away' && pot) pot.classList.add('is-away');
      if (button.dataset.step === 'knob-off' && hotPlate) hotPlate.classList.add('is-cool');
      if (button.dataset.step === 'cool-down' && hotPlate) hotPlate.classList.add('is-cool');
      speak(outcome.praise || '');
      if (outcome.done) {
        showDone();
      } else {
        showStep();
      }
      return;
    }
    // Not the expected step yet: guide back to it, nothing else changes.
    if (outcome.hint && promptElement) promptElement.textContent = outcome.hint;
    glowExpected();
    if (outcome.hint) speak(outcome.hint);
  }

  root.querySelectorAll('[data-level]').forEach((button) => {
    button.addEventListener('click', () => start(button.dataset.level));
  });
  root.querySelectorAll('[data-step]').forEach((button) => {
    button.addEventListener('click', onTap);
  });
  if (repeatButton) {
    repeatButton.addEventListener('click', () => {
      if (game && !game.done) showStep();
    });
  }
  if (backButton) {
    backButton.addEventListener('click', () => {
      if (play) play.hidden = true;
      if (result) result.hidden = true;
      if (setup) setup.hidden = false;
      game = null;
    });
  }
  if (playAgainButton) {
    playAgainButton.addEventListener('click', () => {
      if (game) start(game.levelId);
    });
  }
  if (resultBackButton) {
    resultBackButton.addEventListener('click', () => {
      if (result) result.hidden = true;
      if (play) play.hidden = true;
      if (setup) setup.hidden = false;
      game = null;
    });
  }
})();
