/* Feature-gated Amazon ZIP staging user interface. No extraction in the browser. */
(() => {
  'use strict';
  const selector = 'form[data-amazon-staging-url][data-amazon-source]';
  const sessions = new WeakMap();
  const storageKey = source => 'simpleoffice.amazon-stage.v1:' + source;
  const bytes = value => (Number(value || 0) / 1048576).toFixed(1) + ' MiB';

  function saved(form) {
    try { return JSON.parse(sessionStorage.getItem(storageKey(form.dataset.amazonSource)) || 'null'); }
    catch (_) { return null; }
  }
  function persist(form, record) {
    try {
      if (record) sessionStorage.setItem(storageKey(form.dataset.amazonSource), JSON.stringify(record));
      else sessionStorage.removeItem(storageKey(form.dataset.amazonSource));
    } catch (_) {
      // Current-page pause remains possible; only reload/reselection resume is unavailable.
      form.querySelector('[data-stage-resume-note]').hidden = false;
    }
  }
  function renderPreview(form, html) {
    const incoming = new DOMParser().parseFromString(html, 'text/html').querySelector('main#main-content');
    const current = form.closest('main#main-content');
    if (!incoming || !current) return false;
    const replacement = document.importNode(incoming, true);
    replacement.querySelectorAll('script').forEach(element => element.remove());
    current.replaceWith(replacement);
    const heading = replacement.querySelector('h1');
    if (heading) {
      heading.tabIndex = -1;
      heading.focus();
    }
    return true;
  }
  function ensure(form) {
    if (sessions.has(form)) return sessions.get(form);
    const status = form.querySelector('[data-amazon-zip-status]');
    const meter = form.querySelector('[data-stage-progress]');
    const submit = form.querySelector('button[type="submit"]');
    const pause = form.querySelector('[data-stage-pause]');
    const cancel = form.querySelector('[data-stage-cancel]');
    const field = form.querySelector('input[name="orders"]');
    const labels = form.dataset;
    const csrf = form.querySelector('input[name="_csrf_token"]')?.value;
    if (!csrf || !scopeAvailable() || !status || !meter || !submit || !pause || !cancel || !field)
      return null;
    const label = (name, fallback = labels.stageError) => labels[name] || fallback || '';
    const errorText = code => {
      if (code === 'resume_mismatch') return label('stageMismatch');
      if (code === 'http_404') return label('stageExpired');
      if (code === 'http_507') return label('stageDisk');
      if (code === 'http_413') return label('stageLimit');
      return label('stagePaused');
    };
    const controller = window.SimpleOfficeStagedUpload.createStagedUpload({
      base: labels.amazonStagingUrl, origin: window.location.origin, csrf,
      checkpoint: record => persist(form, record),
      report: event => {
        const {phase, loaded, total, code, record} = event;
        const running = ['hashing', 'uploading', 'sending_chunk', 'processing'].includes(phase);
        const processing = phase === 'processing';
        form.setAttribute('aria-busy', running ? 'true' : 'false');
        field.disabled = running;
        submit.disabled = running;
        submit.textContent = ['paused', 'cancel_pending', 'processing_failed'].includes(phase)
          ? label('stageResume') : label('stageSubmit');
        pause.hidden = !running || processing;
        pause.disabled = processing;
        cancel.hidden = !running && !record && !saved(form);
        cancel.disabled = processing;
        meter.hidden = phase === 'idle' || phase === 'cancelled';
        if (Number.isSafeInteger(total) && total > 0) {
          meter.max = total;
          meter.value = Math.max(0, Math.min(Number(loaded || 0), total));
        }
        if (phase === 'hashing') status.textContent = label('stageHashing') + ' ' + bytes(loaded) + ' / ' + bytes(total);
        else if (['uploading', 'sending_chunk'].includes(phase)) status.textContent = label('stageVerified') + ' ' + bytes(loaded) + ' / ' + bytes(total);
        else if (processing) status.textContent = label('stageProcessing');
        else if (phase === 'paused') status.textContent = errorText(code);
        else if (phase === 'processing_failed') status.textContent = label('stageProcessingError');
        else if (phase === 'cancel_pending') status.textContent = label('stageCancelPending');
        else if (phase === 'cancelled') status.textContent = label('stageCancelled');
      },
    });
    pause.addEventListener('click', () => controller.pause());
    cancel.addEventListener('click', async () => {
      if (await controller.cancel(saved(form), labels.amazonSource)) {
        submit.textContent = label('stageSubmit');
      }
    });
    const resume = saved(form);
    if (resume) {
      submit.textContent = label('stageResume');
      status.textContent = label('stageReselect');
      cancel.hidden = false;
    }
    const result = {controller, field, status, labels};
    sessions.set(form, result);
    return result;
  }

  function scopeAvailable() {
    return Boolean(window.SimpleOfficeStagedUpload && window.SimpleOfficeStreamHash && window.fetch);
  }
  // Existing one-part ZIP upload remains the fallback when the new server route
  // is not advertised. Never intercept standalone CSV/JSON/PDF submissions.
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches(selector)) return;
    if (!form.dataset.amazonStagingUrl || !form.dataset.amazonSource || !scopeAvailable()) return;
    const file = form.querySelector('input[name="orders"]')?.files?.[0];
    if (!file || !/\.zip$/i.test(file.name)) return;
    const ui = ensure(form);
    if (!ui) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (form.querySelector('input[name="pdfs"]')?.files?.length) {
      ui.status.textContent = ui.labels.stageSeparate;
      return;
    }
    const result = await ui.controller.start(file, form.dataset.amazonSource, saved(form));
    if (['complete', 'preview_rejected'].includes(result.state) && !renderPreview(form, result.html))
      ui.status.textContent = ui.labels.stageError;
  }, true);
  // A reloaded tab may cancel its prior staged ZIP before reselecting a file.
  document.querySelectorAll(selector).forEach(form => { if (form.dataset.amazonStagingUrl && form.dataset.amazonSource) ensure(form); });
})();
