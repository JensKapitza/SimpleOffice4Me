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
  const knob = root.querySelector('[data-active-knob]');
  const knobValue = root.querySelector('[data-knob-value]');
  const heat = root.querySelector('[data-heat]');
  const temperature = root.querySelector('[data-temperature]');
  const hotPlate = root.querySelector('[data-hot-plate]');

  const speechControls = root.querySelector('[data-kitchen-speech-controls]');
  let game = null;

  function moveSpeechControls(name) {
    const slot = root.querySelector(`[data-kitchen-speech-slot="${name}"]`);
    // Move the existing live region and buttons, not a second player/status.
    if (slot && speechControls && speechControls.parentElement !== slot) slot.appendChild(speechControls);
  }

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

  function showStep(prefix = '') {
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
    speak([prefix, stepText.prompt].filter(Boolean).join(' '));
  }

  function updateStove() {
    const off = logic.isStoveOff(game);
    const cool = logic.isPlateCool(game);
    if (stove) stove.classList.toggle('is-off', off);
    if (hotPlate) hotPlate.classList.toggle('is-cool', cool);
    if (knob) {
      knob.setAttribute('x2', off ? '500' : '514');
      knob.setAttribute('y2', off ? '224' : '250');
    }
    if (knobValue) knobValue.textContent = off ? '0' : '9';
    if (heat) heat.textContent = off && !cool
      ? text('Herd aus, Platte noch heiß.', 'Stove off, burner still hot.')
      : '';
  }

  function showDone(praise) {
    if (!game) return;
    if (play) play.hidden = true;
    if (result) result.hidden = false;
    const title = text('Gut gemacht: Du hast Hilfe geholt!', 'Well done: you got help!');
    if (resultTitle) resultTitle.textContent = title;
    if (resultCopy) {
      resultCopy.textContent = text(
        'Am echten Herd gilt: Abstand halten und Erwachsene holen. Nichts anfassen.',
        'At a real stove: Keep back and get a grown-up. Do not touch anything.',
      );
    }
    const summary = root.querySelector('[data-result-temperature]');
    if (summary) summary.textContent = temperature ? temperature.textContent : '';
    moveSpeechControls("result");
    if (resultTitle) resultTitle.focus();
    speak([praise, title].filter(Boolean).join(' '));
  }

  function start(levelId) {
    game = logic.createGame(levelId);
    root.dataset.activeLevel = game.levelId;
    root.querySelectorAll('[data-step]').forEach((button) => {
      button.hidden = !game.steps.includes(button.dataset.step);
    });
    if (praiseElement) praiseElement.textContent = '';
    if (temperature) temperature.textContent = '';
    if (setup) setup.hidden = true;
    if (result) result.hidden = true;
    if (play) play.hidden = false;
    moveSpeechControls("play");
    updateStove();
    if (titleElement) {
      const level = (config.levels || {})[game.levelId] || {};
      titleElement.textContent = text(
        `Sicher in der Küche · ${level.ageDe || ''}`,
        `Safe in the kitchen · ${level.ageEn || ''}`,
      );
    }
    showStep();
    if (game.levelId === '2-3') {
      const help = root.querySelector('[data-step="fetch-adult"]');
      if (help) {
        help.focus({preventScroll: true});
        // Age selection can scroll the page; bring the actual child action
        // into view rather than focusing the title above it.
        help.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
      }
    } else if (titleElement) titleElement.focus();
  }

  function onTap(event) {
    const button = event.currentTarget;
    if (!game || game.done) return;
    const outcome = logic.tap(game, button.dataset.step, language);
    if (outcome.advanced) {
      if (praiseElement) praiseElement.textContent = outcome.praise || '';
      updateStove();
      if (button.dataset.step === 'measure' && temperature) {
        temperature.textContent = text('Kochwasser im Spiel: etwa 100 °C', 'Cooking water in the game: about 100 °C');
      }
      if (outcome.done) {
        showDone(outcome.praise);
      } else {
        showStep(outcome.praise);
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
  function returnToSetup() {
    const previousLevel = game?.levelId;
    window.KidsShared?.stopAudio?.();
    if (play) play.hidden = true;
    if (result) result.hidden = true;
    if (setup) setup.hidden = false;
    moveSpeechControls("setup");
    game = null;
    delete root.dataset.activeLevel;
    const levels = [...root.querySelectorAll('[data-level]')];
    const previous = levels.find(button => button.dataset.level === previousLevel);
    (previous || levels[0])?.focus();
  }

  if (backButton) {
    backButton.addEventListener('click', returnToSetup);
  }
  if (playAgainButton) {
    playAgainButton.addEventListener('click', () => {
      if (game) start(game.levelId);
    });
  }
  if (resultBackButton) {
    resultBackButton.addEventListener('click', returnToSetup);
  }
})();
