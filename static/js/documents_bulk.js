/* Bulk document actions: serialize local writes and keep uncertain results visible. */
(() => {
  'use strict';
  const bar = document.querySelector('[data-bulk-bar]');
  if (!bar) return;
  const CHUNK = 25;
  const boxes = () => Array.from(document.querySelectorAll('[data-bulk-select]'));
  const find = name => bar.querySelector(`[data-bulk-${name}]`);
  const count = find('count');
  const status = find('status');
  const progress = find('progress');
  const progressBar = find('progress-bar');
  const reload = find('reload');
  const tags = find('tags');
  const folder = find('folder');
  const tagApply = find('tags-apply');
  const moveApply = find('move-apply');
  const phasegrid = find('phasegrid');
  const english = bar.dataset.bulkLanguage === 'en';
  const phasegridText = english ? {
    range: 'Select 2–8 documents, up to 4 MiB total.',
    running: 'Packing selected documents…', done: 'PhaseGrid archive download requested.',
    tooLarge: 'The selected files exceed 4 MiB in total.',
    names: 'Archive names must be distinct and safe. Change the selection.',
    unavailable: 'A selected document is no longer available.',
    busy: 'PhaseGrid is busy. Please try again later.', failed: 'The archive could not be downloaded.',
  } : {
    range: '2–8 Dokumente mit insgesamt bis zu 4 MiB auswählen.',
    running: 'Ausgewählte Dokumente werden gepackt…', done: 'Download des PhaseGrid-Archivs angefordert.',
    tooLarge: 'Die ausgewählten Dateien sind zusammen größer als 4 MiB.',
    names: 'Die Dateinamen müssen gültig und eindeutig sein. Ändere die Auswahl.',
    unavailable: 'Ein ausgewähltes Dokument ist nicht mehr verfügbar.',
    busy: 'PhaseGrid ist ausgelastet. Bitte später erneut versuchen.', failed: 'Das Archiv konnte nicht heruntergeladen werden.',
  };
  const archivePhases = new Map(english
    ? [['raw', 'Uncompressed'], ['per-file', 'Per file'], ['clipped', 'Block boundaries'],
      ['overlap', 'Overlapping'], ['chain', 'Chained'], ['mixed-per-file', 'Best method per file']]
    : [['raw', 'Unkomprimiert'], ['per-file', 'Pro Datei'], ['clipped', 'Blockgrenzen'],
      ['overlap', 'Überlappend'], ['chain', 'Verkettet'], ['mixed-per-file', 'Bestes Verfahren pro Datei']]);
  const archiveResult = (headers, size) => {
    const phase = archivePhases.get(headers.get('X-PhaseGrid-Mode'));
    const bytes = headers.get('X-PhaseGrid-Original-Bytes');
    if (!phase || typeof bytes !== 'string' || !/^\d{1,7}$/.test(bytes) ||
        Number(bytes) > 4 * 1024 * 1024 || !Number.isSafeInteger(size) || size <= 0) return phasegridText.done;
    const format = new Intl.NumberFormat(english ? 'en' : 'de');
    return english
      ? `${phasegridText.done} Phase: ${phase}. Original: ${format.format(Number(bytes))} bytes. Archive: ${format.format(size)} bytes.`
      : `${phasegridText.done} Phase: ${phase}. Original: ${format.format(Number(bytes))} Byte. Archiv: ${format.format(size)} Byte.`;
  };
  const words = bar.dataset.bulkLanguage === 'en'
    ? {running: 'Processing…', updated: 'updated', failed: 'failed', unknown: 'unconfirmed',
      unsent: 'not sent', tagsRequired: 'Enter at least one tag.', folderRequired: 'Enter a target folder.',
      review: 'Reload the list to check the result before trying again.'}
    : {running: 'Wird verarbeitet…', updated: 'aktualisiert', failed: 'fehlgeschlagen', unknown: 'unbestätigt',
      unsent: 'nicht gesendet', tagsRequired: 'Gib mindestens ein Tag ein.', folderRequired: 'Gib einen Zielordner ein.',
      review: 'Lade die Liste neu und prüfe das Ergebnis, bevor du es erneut versuchst.'};
  let locked = false;
  let activeArchive = null;

  function selected() {
    return [...new Set(boxes().filter(box => box.checked).map(box => box.value))];
  }
  function refresh() {
    const total = selected().length;
    bar.hidden = total === 0 && !locked;
    if (count) count.textContent = String(total);
    if (phasegrid) {
      phasegrid.disabled = locked || total < 2 || total > 8;
      phasegrid.title = phasegridText.range;
    }
  }
  boxes().forEach(box => {
    box.addEventListener('click', event => event.stopPropagation());
    box.addEventListener('change', refresh);
  });
  refresh();

  function setProgress(done, total) {
    if (!progress || !progressBar) return;
    progress.hidden = total === 0;
    const percent = total ? Math.round((done / total) * 100) : 0;
    progress.setAttribute('aria-valuenow', String(percent));
    progressBar.style.width = `${percent}%`;
  }

  function outcomes(chunk, data) {
    if (!Array.isArray(data?.updated) || !Array.isArray(data?.failed)) throw new Error('Invalid bulk reply');
    const requested = new Set(chunk);
    const updated = new Set(data.updated);
    const failed = new Set(data.failed.map(item => item?.id));
    if (updated.size !== data.updated.length || failed.size !== data.failed.length ||
        [...updated, ...failed].some(id => !requested.has(id)) ||
        [...updated].some(id => failed.has(id))) {
      throw new Error('Invalid bulk reply');
    }
    return {updated: updated.size, failed: failed.size, unknown: chunk.length - updated.size - failed.size};
  }

  async function run(url, extra) {
    if (locked) return;
    const ids = selected();
    if (!ids.length) return;
    // All buttons share this guard; even a second queued event cannot start another batch.
    locked = true;
    if (phasegrid) phasegrid.disabled = true;
    [...boxes(), tags, folder, tagApply, moveApply].forEach(control => { control.disabled = true; });
    if (status) status.textContent = words.running;
    let sent = 0, updated = 0, failed = 0, unknown = 0;
    setProgress(0, ids.length);
    while (sent < ids.length && !unknown) {
      const chunk = ids.slice(sent, sent + CHUNK);
      sent += chunk.length;
      try {
        const response = await fetch(url, {
          method: 'POST',
          redirect: 'error',
          headers: {'Content-Type': 'application/json', Accept: 'application/json'},
          body: JSON.stringify({ids: chunk, ...extra}),
        });
        if (!response.ok) throw new Error('Bulk request failed');
        const result = outcomes(chunk, await response.json());
        updated += result.updated;
        failed += result.failed;
        unknown += result.unknown;
      } catch {
        // The server may already have committed part or all of a lost reply.
        unknown += chunk.length;
      }
      setProgress(sent, ids.length);
    }
    const unsent = ids.length - sent;
    if (status) {
      const summary = [`${updated}/${ids.length} ${words.updated}`];
      if (failed) summary.push(`${failed} ${words.failed}`);
      if (unknown) summary.push(`${unknown} ${words.unknown}`);
      if (unsent) summary.push(`${unsent} ${words.unsent}`);
      status.textContent = summary.join(' · ') + (failed || unknown ? '. ' + words.review : '.');
    }
    if (failed || unknown) {
      if (reload) reload.hidden = false;
    } else {
      window.setTimeout(() => window.location.reload(), 800);
    }
  }

  phasegrid?.addEventListener('click', async () => {
    const ids = selected();
    if (locked || ids.length < 2 || ids.length > 8) return;
    locked = true;
    const controls = [...boxes(), tags, folder, tagApply, moveApply].filter(Boolean);
    const original = controls.map(control => control.disabled);
    controls.forEach(control => { control.disabled = true; });
    refresh();
    status.textContent = phasegridText.running;
    const controller = new AbortController();
    const operation = {controller, restore() {
      controls.forEach((control, index) => { control.disabled = original[index]; });
      locked = false;
      refresh();
    }};
    activeArchive = operation;
    try {
      const response = await fetch(bar.dataset.bulkPhasegridUrl, {
        method: 'POST', redirect: 'error', signal: controller.signal,
        headers: {Accept: 'application/vnd.simpleoffice.phasegrid', 'Content-Type': 'application/json',
          'X-CSRF-Token': bar.dataset.bulkPhasegridCsrf},
        body: JSON.stringify({ids}),
      });
      if (activeArchive !== operation) return;
      if (!response.ok) {
        const message = {404:'unavailable', 409:'names', 413:'tooLarge', 503:'busy'}[response.status] || 'failed';
        status.textContent = phasegridText[message];
        return;
      }
      const archiveType = response.headers.get('Content-Type')?.split(';', 1)[0].trim();
      if (!['application/vnd.simpleoffice.phasegrid', 'application/vnd.simpleoffice.phasegrid-bundle'].includes(archiveType)) {
        throw new Error('Unexpected archive response');
      }
      const blob = await response.blob();
      if (activeArchive !== operation) return;
      const url = URL.createObjectURL(blob);
      const download = document.createElement('a');
      download.href = url;
      download.download = archiveType === 'application/vnd.simpleoffice.phasegrid-bundle'
        ? 'simpleoffice.phasegrid-bundle' : 'simpleoffice.phasegrid';
      document.body.append(download);
      try { download.click(); }
      finally {
        download.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      status.textContent = archiveResult(response.headers, blob.size);
    } catch (error) {
      if (activeArchive === operation) status.textContent = phasegridText.failed;
    } finally {
      if (activeArchive === operation) {
        activeArchive = null;
        operation.restore();
      }
    }
  });

  window.addEventListener('pagehide', () => {
    const operation = activeArchive;
    if (!operation) return;
    // A cached page must not start a download or unlock a newer bulk action.
    activeArchive = null;
    operation.controller.abort();
    operation.restore();
    status.textContent = '';
  });

  reload?.addEventListener('click', () => window.location.reload());
  function apply(url, field, key, isValid, message) {
    if (locked) return;
    const value = field.value.trim();
    if (!isValid(value)) {
      if (status) status.textContent = message;
      field.focus();
      return;
    }
    run(url, {[key]: value});
  }

  tagApply.addEventListener('click', () =>
    apply(bar.dataset.bulkTagsUrl, tags, 'tags', value => value.split(',').some(tag => tag.trim()), words.tagsRequired));
  moveApply.addEventListener('click', () =>
    apply(bar.dataset.bulkMoveUrl, folder, 'folder', Boolean, words.folderRequired));
})();
