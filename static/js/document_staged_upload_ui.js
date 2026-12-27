/* Resumable ordinary document form; the standard picker hands off eligible large files. */
(() => {
  'use strict';
  for (const form of document.querySelectorAll('form[data-document-stage-url]')) {
    if (!window.SimpleOfficeStagedUpload || !window.SimpleOfficeStreamHash) continue;
    const field = form.querySelector('input[type="file"]');
    const submit = form.querySelector('button[type="submit"]');
    const pause = form.querySelector('[data-stage-pause]');
    const cancel = form.querySelector('[data-stage-cancel]');
    const meter = form.querySelector('[data-stage-progress]');
    const status = form.querySelector('[data-stage-status]');
    const open = form.querySelector('[data-stage-open]');
    const selected = form.querySelector('[data-stage-selected]');
    const next = form.querySelector('[data-stage-new]');
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
    if (!csrf) continue;
    const en = form.dataset.language === 'en';
    const tr = (de, english) => en ? english : de;
    const key = 'simpleoffice.document-stage.v1:' + form.dataset.documentStageOwner;
    const saved = () => {
      try { return JSON.parse(sessionStorage.getItem(key) || 'null'); } catch (_) { return null; }
    };
    let memory = saved(), complete = false, handedFile = null, afterSuccess = null, active = false;
    const persist = record => {
      memory = record;
      try {
        if (record) sessionStorage.setItem(key, JSON.stringify(record));
        else sessionStorage.removeItem(key);
      } catch (_) { /* Current-page resume remains available. */ }
    };
    const mib = value => (Number(value || 0) / 1048576).toFixed(1) + ' MiB';
    const controller = window.SimpleOfficeStagedUpload.createStagedUpload({
      base: form.dataset.documentStageUrl, origin: window.location.origin, csrf, purpose: 'document-file',
      checkpoint: persist,
      report: ({phase, loaded, total, code, record}) => {
        const busy = ['hashing', 'uploading', 'sending_chunk', 'processing'].includes(phase);
        const processing = phase === 'processing';
        form.setAttribute('aria-busy', busy ? 'true' : 'false');
        field.disabled = busy; submit.disabled = busy;
        submit.textContent = ['paused', 'processing_failed', 'cancel_pending'].includes(phase)
          ? tr('Import fortsetzen', 'Resume import') : tr('Import starten', 'Start import');
        pause.hidden = !busy || processing;
        cancel.hidden = !busy && !record && !memory;
        cancel.disabled = processing;
        meter.hidden = phase === 'cancelled';
        if (Number.isSafeInteger(total) && total > 0) {
          meter.max = total; meter.value = Math.max(0, Math.min(Number(loaded || 0), total));
        }
        if (phase === 'hashing') status.textContent = tr('Prüfsumme berechnen: ', 'Calculating hash: ') + mib(loaded) + ' / ' + mib(total);
        else if (['uploading', 'sending_chunk'].includes(phase)) status.textContent = tr('Bestätigt übertragen: ', 'Transfer confirmed: ') + mib(loaded) + ' / ' + mib(total);
        else if (processing) status.textContent = tr('Original prüfen und übernehmen …', 'Verifying and importing original…');
        else if (phase === 'processing_failed') status.textContent = tr('Abschluss nicht bestätigt. Bitte fortsetzen, nicht erneut importieren.', 'Completion not confirmed. Resume, do not import again.');
        else if (phase === 'paused') {
          const message = {
            http_413: tr('Konfiguriertes Limit erreicht. Einstellungen oder Datei prüfen.', 'Configured limit reached. Check the settings or file.'),
            http_507: tr('Nicht genügend freier Speicher.', 'Not enough free storage.'),
            http_404: tr('Upload abgelaufen oder Zugriff entzogen. Abbrechen und gegebenenfalls neu beginnen.', 'Upload expired or access revoked. Cancel and restart if appropriate.'),
            invalid_selection: tr('Die Datei ist leer oder ihre Größe nicht verfügbar. Bitte eine lesbare Datei auswählen.', 'The file is empty or its size is unavailable. Select a readable file.'),
            file_unreadable: tr('Datei nicht mehr lesbar. Dieselbe Datei erneut auswählen und fortsetzen.', 'File no longer readable. Reselect the same file and resume.'),
            file_changed: tr('Datei nicht vollständig lesbar. Dieselbe Datei erneut auswählen und fortsetzen.', 'File could not be read completely. Reselect the same file and resume.'),
            resume_mismatch: tr('Bitte dieselbe Datei erneut auswählen.', 'Please select the same file again.'),
          };
          status.textContent = message[code] || tr('Unterbrochen. Import fortsetzen.', 'Interrupted. Resume import.');
        } else if (phase === 'cancel_pending') status.textContent = tr('Abbruch nicht bestätigt. Bitte erneut prüfen.', 'Cancellation unconfirmed. Please try again.');
        else if (phase === 'cancelled') status.textContent = tr('Upload abgebrochen.', 'Upload cancelled.');
        else if (phase === 'complete') status.textContent = tr('Original geprüft und gespeichert.', 'Original verified and stored.');
      },
    });
    status.tabIndex = -1;
    submit.disabled = false;
    status.textContent = memory ? tr('Dieselbe Datei erneut auswählen und fortsetzen.', 'Select the same file again and resume.')
      : tr('Datei auswählen. Noch nichts gespeichert.', 'Select a file. Nothing stored yet.');
    if (memory) { submit.textContent = tr('Import fortsetzen', 'Resume import'); cancel.hidden = false; }
    function setHandoff(file, done) {
      handedFile = file;
      afterSuccess = done;
      field.required = false;
      field.value = '';
      selected.textContent = tr('Ausgewählt: ', 'Selected: ') + file.name;
      selected.hidden = false;
      status.focus();
    }
    function clearHandoff() {
      handedFile = null; afterSuccess = null; field.required = true;
      selected.textContent = ''; selected.hidden = true;
    }
    async function run(file) {
      if (!file || active || complete) return;
      active = true;
      try {
        const result = await controller.start(file, file.name, memory);
        if (result.state === 'complete') {
          complete = true;
          submit.disabled = true; field.disabled = true;
          open.href = form.dataset.documentDetailUrl.replace('__id__', encodeURIComponent(result.documentId));
          open.hidden = false; next.hidden = false; open.focus();
          afterSuccess?.();
          afterSuccess = null;
        }
      } finally { active = false; }
    }
    // The existing Documents form already knows which picker, archive and
    // preview options are active. It only hands us one ordinary large file.
    window.SimpleOfficeOrdinaryStage = Object.freeze({
      offer(file, done) {
        if (!file || file.size <= window.SimpleOfficeStagedUpload.MAX_CHUNK) return false;
        if (active) return true;
        if (complete) {
          status.textContent = tr('Ein Import ist abgeschlossen. Bitte Dokument öffnen oder weitere Datei importieren wählen.', 'An import is complete. Open the document or choose Import another file.');
          status.focus();
          return true;
        }
        // Never replace a pending file or restart silently; a different content
        // hash is refused by the controller, with explicit cancel still possible.
        setHandoff(file, done);
        void run(file);
        return true;
      },
      busy: () => active,
    });
    next.addEventListener('click', () => {
      if (!complete || active) return;
      complete = false;
      clearHandoff();
      field.disabled = false; field.value = ''; submit.disabled = false;
      open.hidden = true; open.removeAttribute('href'); next.hidden = true; meter.hidden = true;
      status.textContent = tr('Datei auswählen. Noch nichts gespeichert.', 'Select a file. Nothing stored yet.');
      field.focus();
    });
    field.addEventListener('change', clearHandoff);
    form.addEventListener('submit', event => {
      event.preventDefault();
      void run(handedFile || field.files?.[0]);
    });
    pause.addEventListener('click', () => controller.pause());
    cancel.addEventListener('click', async () => {
      if (await controller.cancel(memory, memory?.filename || '')) clearHandoff();
    });

  }
})();
