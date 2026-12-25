/* One cancelable Kids audio queue. Prompt text travels only in an authenticated
   same-origin POST, never in an audio URL or browser speech API. */
(() => {
  const FAMILIES = {'de-DE': 'kids-de', 'en-US': 'kids-en'};
  const owner = {};
  let active = null;

  function endpoint() {
    return document.querySelector('[data-tts-url]')?.dataset.ttsUrl || '/kids/lernen/sprache';
  }

  function normalizeLanguage(language) {
    return String(language || '').toLowerCase().startsWith('en') ? 'en-US' : 'de-DE';
  }

  function localURL(value) {
    const url = new URL(value, window.location.href);
    if (!['http:', 'https:'].includes(url.protocol) || url.origin !== window.location.origin ||
        url.username || url.password || url.hash) throw new Error('Not a local audio URL');
    return url;
  }

  function stop() {
    active?.finish(false);
  }

  function playMedia(source, run, statusElement, synthesizedLang) {
    return new Promise(resolve => {
      let player;
      let waiting = false;
      let retried = false;
      const retryButton = synthesizedLang && statusElement?.parentElement?.querySelector?.('[data-kids-retry-audio]');
      function clearRetry() {
        if (retryButton) {
          retryButton.hidden = true;
          retryButton.onclick = null;
        }
        if (waiting && statusElement) statusElement.textContent = '';
        waiting = false;
      }
      const finish = ok => {
        if (run.release !== finish) return;
        run.release = null;
        clearRetry();
        if (player) {
          try { player.pause(); } catch {}
          try { player.removeAttribute?.('src'); player.load?.(); } catch {}
        }
        resolve(ok);
      };
      function failed(error) {
        if (active !== run || run.release !== finish) return;
        if (synthesizedLang && error?.name === 'NotAllowedError') {
          if (retryButton && !retried) {
            waiting = true;
            statusElement.textContent = synthesizedLang === 'en-US'
              ? 'Your audio is ready. Tap Play.'
              : 'Dein Ton ist bereit. Tippe auf Abspielen.';
            retryButton.hidden = false;
            retryButton.onclick = () => {
              if (active !== run || run.release !== finish || !waiting) return;
              retried = true;
              // Keep keyboard focus usable when the explicit retry button
              // disappears. Do not steal focus on an asynchronous error.
              if (document.activeElement === retryButton) {
                statusElement.parentElement.querySelector('[data-kids-stop-audio]')?.focus?.();
              }
              clearRetry();
              attempt();
            };
            return;
          }
          run.failureCode = 'playback_blocked';
        }
        finish(false);
      }
      function attempt() {
        try { player.play()?.catch(failed); }
        catch (error) { failed(error); }
      }
      run.release = finish;
      try {
        player = new window.Audio(source);
        player.addEventListener('playing', () => {
          if (active === run && run.release === finish && statusElement) statusElement.textContent = '';
        }, {once: true});
        player.addEventListener('ended', () => finish(true), {once: true});
        player.addEventListener('error', () => finish(false), {once: true});
        player.addEventListener('pause', () => finish(false), {once: true});
        attempt();
      } catch {
        finish(false);
      }
    });
  }

  async function speakPart(part, lang, run, statusElement) {
    const value = typeof part.text === 'function' ? part.text() : part.text;
    const text = String(value ?? '').trim();
    if (!text || active !== run) return false;
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
    if (!csrf) return false;
    let url;
    try {
      const endpointUrl = localURL(endpoint());
      if (endpointUrl.search) return false;
      const response = await window.fetch(endpointUrl.href, {
        method: 'POST',
        credentials: 'same-origin',
        redirect: 'error',
        cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
        body: JSON.stringify({text, lang, purpose: part.purpose === 'instructions' ? 'instructions' : ''}),
        signal: run.controller.signal,
      });
      if (active !== run) return false;
      if (!response.ok) {
        try {
          const error = await response.json();
          if (active === run && ['speech_disabled', 'piper_unavailable', 'android_speech_unavailable'].includes(error?.error)) {
            run.failureCode = error.error;
          }
        } catch { /* Do not show arbitrary server errors. */ }
        return false;
      }
      if (!/^audio\/(?:wav|x-wav)(?:\s*;|$)/i.test(response.headers.get('Content-Type') || '')) return false;
      const blob = await response.blob();
      if (active !== run || !blob.size) return false;
      url = window.URL.createObjectURL(blob);
      run.objectURL = url;
      return await playMedia(url, run, statusElement, lang);
    } catch {
      return false;
    } finally {
      if (url && run.objectURL === url) {
        run.objectURL = null;
        window.URL.revokeObjectURL(url);
      }
    }
  }

  function unavailable(status, language, code) {
    if (!status) return;
    const english = language === 'en-US';
    const hints = {
      playback_blocked: english ? 'Playback was blocked. Tap Hear again or read the question.'
        : 'Wiedergabe wurde blockiert. Tippe auf Nochmal hören oder lies die Aufgabe.',
      speech_disabled: english ? 'Reading aloud is turned off. Ask a grown-up to check speech settings.'
        : 'Vorlesen ist ausgeschaltet. Bitte einen Erwachsenen, die Sprachausgabe zu prüfen.',
      piper_unavailable: english ? 'Ask a grown-up to set up a local voice in Settings → Optional components.'
        : 'Bitte einen Erwachsenen, unter Einstellungen → Optionale Komponenten eine lokale Stimme einzurichten.',
      android_speech_unavailable: english ? 'Ask a grown-up to install or select an offline voice in Android speech settings.'
        : 'Bitte einen Erwachsenen, in den Android-Sprachausgabe-Einstellungen eine Offline-Stimme einzurichten.',
    };
    status.textContent = hints[code] || (english
      ? 'Read-aloud is unavailable. Read the question or tap Hear again.'
      : 'Vorlesen gerade nicht möglich. Lies die Aufgabe oder tippe auf Nochmal hören.');
  }

  function playSequence(parts, statusElement) {
    stop();
    if (document.hidden || !parts.length) return Promise.resolve(false);
    if (typeof window.Audio !== 'function' || typeof window.AbortController !== 'function') {
      unavailable(statusElement, normalizeLanguage(parts[0].lang));
      return Promise.resolve(false);
    }
    return new Promise(resolve => {
      const run = {controller: new window.AbortController(), release: null, objectURL: null};
      active = run;
      run.finish = result => {
        if (active !== run) return;
        active = null;
        run.controller.abort();
        run.release?.(false);
        if (run.objectURL) {
          window.URL.revokeObjectURL(run.objectURL);
          run.objectURL = null;
        }
        resolve(result);
      };
      if (typeof window.CustomEvent === 'function') {
        window.dispatchEvent(new window.CustomEvent('simpleoffice:speech-start', {detail: {owner}}));
      }
      void (async () => {
        let failedLang = null;
        for (const part of parts) {
          if (active !== run) return;
          const lang = normalizeLanguage(part.lang);
          const recording = part.url && localURL(part.url).href;
          let ok = recording ? await playMedia(recording, run, statusElement) : false;
          if (!ok && active === run && part.fallback) {
            ok = true;
            for (const fallback of part.fallback) {
              if (active !== run) return;
              const completed = await speakPart(fallback, normalizeLanguage(fallback.lang), run, statusElement);
              ok = ok && completed;
            }
          } else if (!ok && active === run) ok = await speakPart(part, lang, run, statusElement);
          if (!ok) failedLang ||= lang;
        }
        if (active === run && failedLang) unavailable(statusElement, failedLang, run.failureCode);
        run.finish(!failedLang);
      })().catch(() => {
        if (active === run) unavailable(statusElement, normalizeLanguage(parts[0].lang));
        run.finish(false);
      });
    });
  }

  function speak(text, lang, statusElement, purpose) {
    return playSequence([{text, lang, purpose}], statusElement);
  }

  document.addEventListener?.('visibilitychange', () => { if (document.hidden) stop(); });
  document.querySelectorAll?.('[data-kids-stop-audio]').forEach(button => button.addEventListener('click', stop));
  window.addEventListener?.('pagehide', stop);
  window.addEventListener?.('simpleoffice:speech-stop', stop);
  window.addEventListener?.('simpleoffice:speech-start', event => {
    if (event.detail?.owner && event.detail.owner !== owner) stop();
  });
  window.KidsPiperVoice = {endpoint, speak, stop, playSequence, normalizeLanguage, families: FAMILIES};
})();
