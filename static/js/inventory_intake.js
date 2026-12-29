/* Preview the capture before the server acknowledgement; no analysis. */
(() => {
  const form = document.querySelector('#intake-capture');
  const input = document.querySelector('#intake-photo');
  const pending = document.querySelector('#intake-pending');
  if (!form || !input || !pending) return;
  const picture = pending.querySelector('[data-intake-pending-photo]');
  const barcode = form.querySelector('#intake-barcode');
  const captureToken = form.querySelector('[name="capture_token"]');
  const batch = document.querySelector('#intake-batch-location');
  const scan = form.querySelector('[data-intake-native-scan]');
  const code = pending.querySelector('[data-intake-pending-barcode]');
  const openSaved = pending.querySelector('[data-intake-open-saved]');
  const status = pending.querySelector('[role="status"]');
  const tabCount = pending.querySelector('[data-intake-tab-count]');
  const english = document.documentElement?.lang === 'en';
  const intakeText = (de, en) => english ? en : de;
  const savedIds = new Set();
  const submit = form.querySelector('[type="submit"]');
  const nativeSaveLimitMs = 8000;
  const initialSubmitLabel = submit.textContent;
  let nativeCapture = null;
  let nativeDestinationEditable = false;
  let previewVersion = 0;
  let uploading = false;
  let openingSaved = false;
  let saved = false;
  let lastSaved = '';
  // A restored or early edit may predate the deferred dirty-event listeners.
  // Never reload over a draft whose live controls differ from its server values.
  const editedElsewhere = () => Boolean(document.querySelector('[data-intake-editor][data-so-dirty="1"]')) ||
    Array.from(document.querySelectorAll('[data-intake-editor] input:not([type="hidden"]), [data-intake-editor] select')).some(field => {
      if (field.tagName === 'SELECT') {
        const initial = Array.from(field.options).find(option => option.defaultSelected) || field.options[0];
        return field.value !== (initial?.value ?? '');
      }
      if (field.type === 'checkbox' || field.type === 'radio') return field.checked !== field.defaultChecked;
      return field.value !== field.defaultValue;
    });
  const batchKey = 'simpleoffice.intake.batch-location';
  if (batch) {
    const scope = batch.dataset.intakeBatchScope;
    batch.value = '';
    try {
      const choice = JSON.parse(window.sessionStorage.getItem(batchKey));
      if (choice?.scope === scope && Array.from(batch.options).some(option => option.value === choice.location)) {
        batch.value = choice.location;
      }
    } catch (_) { /* Storage can be unavailable in private or managed browsers. */ }
    batch.addEventListener('change', () => {
      if (nativeDestinationEditable) nativeCapture?.set('location_id', batch.value);
      try {
        if (batch.value) window.sessionStorage.setItem(batchKey, JSON.stringify({scope, location: batch.value}));
        else window.sessionStorage.removeItem(batchKey);
      } catch (_) { /* The current capture still uses the selected destination. */ }
    });
    // Do not accept a selection while the deferred script is still restoring it.
    batch.disabled = false;
  }
  const showBarcode = () => {
    const value = !input.files[0] ? barcode.value.trim() : '';
    code.hidden = !value;
    code.querySelector('code').textContent = value;
  };
  const lockCapture = (locked) => {
    submit.disabled = locked;
    input.disabled = scan.disabled = barcode.readOnly = locked || Boolean(nativeCapture);
    if (batch) batch.disabled = locked || (Boolean(nativeCapture) && !nativeDestinationEditable);
  };
  const sendCapture = async (data, bounded) => {
    const controller = bounded && typeof AbortController === 'function' ? new AbortController() : null;
    const send = async () => {
      const response = await window.fetch(form.action, {
        method: 'POST', credentials: 'same-origin', headers: {Accept: 'application/json'}, body: data,
        ...(controller ? {signal: controller.signal} : {}),
      });
      return {response, parsed: await response.json()};
    };
    if (!bounded) return send();
    let timer;
    try {
      return await Promise.race([send(), new Promise((_, reject) => {
        timer = setTimeout(() => {
          reject(new Error('Native barcode acknowledgement timed out'));
          controller?.abort();
        }, nativeSaveLimitMs);
      })]);
    } finally {
      clearTimeout(timer);
    }
  };
  const retryNote = intakeText("Speicherung nicht bestätigt. Bitte denselben Scan erneut speichern.", "Save not confirmed. Retry saving the same scan.");

  async function addSavedCard(id, {replace, requireConfirmed = false, onUnconfirmed} = {}) {
    const list = document.querySelector('#intake-draft-cards');
    if (!list || typeof DOMParser !== 'function' || typeof AbortController !== 'function') return false;
    const existing = document.getElementById('draft-' + id);
    if (existing && !replace) return existing.parentElement === list;
    if (replace && (existing !== replace || existing.parentElement !== list)) return false;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 3500);
    try {
      const url = new URL(form.action, window.location.href);
      if (url.origin !== window.location.origin) return false;
      url.pathname = url.pathname.replace(/\/$/, '') + '/' + id + '/card';
      url.search = url.hash = '';
      const response = await window.fetch(url.toString(), {
        method: 'GET', credentials: 'same-origin', redirect: 'error', signal: controller.signal,
      });
      if (!response.ok || !response.headers.get('Content-Type')?.startsWith('text/html')) return false;
      const parsed = new DOMParser().parseFromString(await response.text(), 'text/html');
      const card = parsed.body.firstElementChild;
      if (parsed.body.children.length !== 1 || card?.tagName !== 'ARTICLE' ||
          card.id !== 'draft-' + id || !card.hasAttribute('data-intake-draft-state')) return false;
      if (requireConfirmed && card.dataset.intakeDraftState !== 'confirmed') {
        onUnconfirmed?.(card);
        return false;
      }
      const element = document.importNode(card, true);
      bindIntakeCardControls(element);
      if (replace) {
        if (replace.parentElement !== list) return false;
        replace.querySelector('[data-intake-editor]')?.dispatchEvent(
          new Event('simpleoffice:form-saved', {bubbles: true}),
        );
        replace.replaceWith(element);
      } else list.append(element);
      list.dispatchEvent(new Event('intake:cards-changed'));
      return element;
    } catch (_) {
      // The upload is already committed, so a failed card read must not retry it.
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  const draftList = document.querySelector('#intake-draft-cards');
  const pendingConfirmations = new WeakMap();
  const confirmationSummary = document.querySelector('#intake-confirmation-summary');
  const focusConfirmed = card => {
    if (card.hidden && confirmationSummary) {
      confirmationSummary.textContent = intakeText(
        "Exemplar gespeichert. Der aktuelle Filter blendet die Karte aus.",
        "Item saved. The current filter hides its card.",
      );
      confirmationSummary.focus();
    } else card.querySelector('h3')?.focus();
  };
  draftList?.addEventListener('submit', async event => {
    const editor = event.target;
    const button = event.submitter;
    if (event.defaultPrevented || !editor.matches?.('[data-intake-editor]') ||
        !button?.hasAttribute('data-intake-confirm') || !window.fetch) return;
    if (pendingConfirmations.has(editor)) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    const card = editor.closest('article');
    const id = card?.id.slice(6);
    if (!/^[0-9a-f]{32}$/.test(id ?? '') || card.parentElement !== draftList) return;
    const url = new URL(button.formAction, window.location.href);
    if (url.origin !== window.location.origin) return;
    const live = card.querySelector('[data-intake-confirm-status]');
    if (!live || typeof AbortController !== 'function') return;
    event.preventDefault();
    event.stopPropagation(); // Keep unsaved edits tracked until a persisted card replaces B.
    if (confirmationSummary) confirmationSummary.textContent = '';
    // Read the data before disabling controls; the server still checks CSRF and revision.
    const data = new FormData(editor);
    const controls = Array.from(editor.elements).filter(control => !control.disabled);
    controls.forEach(control => { control.disabled = true; });
    const restore = () => controls.forEach(control => { control.disabled = false; });
    const hasUnclearOutcome = editor.dataset.intakeConfirmUnclear === '1';
    const originalLabel = button.dataset.intakeConfirmLabel || button.textContent;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    pendingConfirmations.set(editor, controller);
    editor.dataset.soAsyncSave = '1';
    live.textContent = intakeText("Bestätigung wird geprüft …", "Checking confirmation …");
    try {
      let confirmed = false;
      if (!hasUnclearOutcome) {
        try {
          const response = await window.fetch(url.toString(), {
            method: 'POST', credentials: 'same-origin', redirect: 'error',
            headers: {Accept: 'application/json'}, body: data, signal: controller.signal,
          });
          const reply = await response.json();
          confirmed = response.ok && reply.ok && reply.draft?.id === id && Boolean(reply.draft.confirmed);
          if (!confirmed && reply?.error && [400, 409, 422].includes(response.status)) {
            if (response.status === 409 && reply.draft?.id === id) {
              const replacement = await addSavedCard(id, {replace: card});
              if (replacement) {
                replacement.querySelector('[data-intake-confirm-status]').textContent = reply.error;
                replacement.querySelector('h3')?.focus();
                return;
              }
            }
            live.textContent = reply.error;
            return;
          }
        } catch (_) { /* A lost response does not imply the server failed to save. */ }
      }
      let unchangedRevision = false;
      const updated = await addSavedCard(id, {
        replace: card, requireConfirmed: true,
        onUnconfirmed: current => {
          const revision = current.querySelector('[data-intake-editor] [name="revision"]')?.value;
          unchangedRevision = typeof revision === 'string' && revision === data.get('revision');
        },
      });
      if (updated) {
        focusConfirmed(updated);
        return;
      }
      if (hasUnclearOutcome && unchangedRevision) {
        delete editor.dataset.intakeConfirmUnclear;
        button.textContent = originalLabel;
        live.textContent = intakeText(
          "Noch nicht bestätigt. Du kannst dieselbe Karte erneut bestätigen.",
          "Not confirmed yet. You can confirm this same card again.",
        );
        return;
      }
      editor.dataset.intakeConfirmUnclear = '1';
      button.dataset.intakeConfirmLabel = originalLabel;
      button.textContent = intakeText("Gespeicherten Stand prüfen", "Check saved state");
      live.textContent = confirmed
        ? intakeText("Bestätigt, aber die Karte konnte nicht geladen werden.", "Confirmed, but the card could not be loaded.")
        : intakeText("Bestätigung unklar. Gespeicherten Stand prüfen; andere Eingaben bleiben erhalten.", "Confirmation unclear. Check saved state; other edits are preserved.");
    } finally {
      clearTimeout(timer);
      restore();
      pendingConfirmations.delete(editor);
      delete editor.dataset.soAsyncSave;
    }
  });

  const revealSavedCard = id => {
    const card = typeof document.getElementById === 'function' ? document.getElementById('draft-' + id) : null;
    if (!card || card.parentElement !== draftList) return false;
    card.dispatchEvent(new Event('intake:open-card', {bubbles: true}));
    card.querySelector('h3')?.focus();
    return true;
  };
  openSaved.addEventListener('click', async () => {
    if (!lastSaved || uploading || openingSaved || nativeCapture && !saved) return;
    if (revealSavedCard(lastSaved)) return;
    if (editedElsewhere()) {
      if (!draftList || typeof DOMParser !== 'function' || typeof AbortController !== 'function') {
        status.textContent = intakeText("Ungespeicherte Änderungen zuerst speichern. Der neue Entwurf ist bereits gespeichert.", "Save your unsaved changes first. The new draft has already been saved.");
        return;
      }
      // The write was already acknowledged. Recover only this authorized
      // fragment, never POST the capture again or reload another editor.
      const id = lastSaved;
      openingSaved = true;
      openSaved.disabled = true;
      lockCapture(true);
      let opened = false;
      try {
        opened = Boolean(await addSavedCard(id)) && revealSavedCard(id);
        status.textContent = opened
          ? intakeText("Gespeicherter Entwurf geöffnet. Andere Eingaben bleiben erhalten.", "Saved draft opened. Other edits are preserved.")
          : intakeText("Entwurf bereits gespeichert; die Karte konnte nicht geladen werden. Öffnen erneut versuchen.", "Draft already saved; its card could not be loaded. Try opening again.");
      } finally {
        openingSaved = false;
        openSaved.disabled = false;
        if (!saved) lockCapture(false);
        if (!opened) openSaved.focus?.();
      }
      return;
    }
    window.location.hash = 'draft-' + lastSaved;
    window.location.reload();
  });
  form.addEventListener('intake:native-scan', () => {
    if (input.files[0] || uploading || openingSaved || saved || nativeCapture) return;
    // Reuse the original payload, including its capture token, until confirmed.
    nativeCapture = new FormData(form);
    form.requestSubmit();
  });
  input.addEventListener('change', async () => {
    const version = ++previewVersion;
    const photo = input.files[0];
    pending.hidden = !photo;
    picture.hidden = !photo;
    code.hidden = true;
    if (!photo) {
      picture.replaceChildren();
      return;
    }
    picture.replaceChildren();
    status.textContent = 'Lokale Foto-Vorschau wird erstellt …';
    try {
      // Decode to pixels and paint a canvas. Never interpret the selected file
      // as markup or assign its bytes to a navigable DOM URL.
      if (typeof window.createImageBitmap !== 'function') throw new Error('Preview decoder unavailable');
      const bitmap = await window.createImageBitmap(photo);
      try {
        if (version !== previewVersion) return;
        const scale = Math.min(1, 1200 / Math.max(bitmap.width, bitmap.height));
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        canvas.className = 'object-fit-cover rounded';
        canvas.setAttribute('role', 'img');
        canvas.setAttribute('aria-label', 'Vorschau des neuen Fotos');
        const context = canvas.getContext('2d');
        if (!context) throw new Error('Canvas preview unavailable');
        context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        picture.replaceChildren(canvas);
        status.textContent = 'Neues Foto · Noch nicht gespeichert';
      } finally {
        bitmap.close?.();
      }
    } catch (_) {
      if (version === previewVersion) {
        picture.replaceChildren();
        status.textContent = 'Foto-Vorschau nicht verfügbar · Das Foto kann trotzdem gespeichert werden';
      }
    }
    if (photo.size <= 12 * 1024 * 1024 && form.requestSubmit) form.requestSubmit();
  });
  form.addEventListener('submit', async event => {
    if (uploading || openingSaved || saved) {
      event.preventDefault();
      return;
    }
    pending.hidden = false;
    picture.hidden = !input.files[0];
    showBarcode();
    status.textContent = intakeText("Privater Entwurf wird gespeichert …", "Saving private draft …");
    if (!window.fetch) return;
    event.preventDefault();
    uploading = true;
    const data = nativeCapture || new FormData(form);
    nativeDestinationEditable = false;
    lockCapture(true);
    form.dataset.soAsyncSave = "1";
    try {
      const {response, parsed} = await sendCapture(data, Boolean(nativeCapture));
      if (!response.ok || !parsed.ok || !/^[0-9a-f]{32}$/.test(parsed.draft?.id)) {
        if (response.status === 400 && parsed?.error_kind === 'location_unavailable' && batch) {
          // The server rejected the location before writing. Retry the same capture
          // token after correcting only the destination; unknown outcomes stay locked.
          const option = Array.from(batch.options).find(row => row.value === data.get('location_id'));
          if (option?.value) option.remove();
          batch.value = '';
          batch.dispatchEvent(new Event('change'));
          if (nativeCapture) {
            nativeDestinationEditable = true;
            nativeCapture.set('location_id', '');
          }
        }
        status.textContent = typeof parsed?.error === 'string' ? parsed.error
          : nativeCapture ? retryNote : 'Speicherung nicht bestätigt. Bitte erneut speichern.';
        return;
      }
      status.textContent = intakeText("Privater Entwurf gespeichert", "Private draft saved");
      saved = true;
      lastSaved = parsed.draft.id;
      if (tabCount && !savedIds.has(lastSaved)) {
        savedIds.add(lastSaved);
        const template = savedIds.size === 1 ? tabCount.dataset.singular : tabCount.dataset.plural;
        tabCount.textContent = template.replace('{count}', String(savedIds.size));
        tabCount.hidden = false;
      }
      if (editedElsewhere()) {
        const cardVisibleInList = await addSavedCard(lastSaved);
        status.textContent += intakeText(" · Andere Entwürfe enthalten noch ungespeicherte Änderungen.", " · Other drafts still have unsaved changes.");
        if (!cardVisibleInList) status.textContent += intakeText(" Die neue Karte konnte nicht geladen werden.", " The new card could not be loaded.");
        openSaved.hidden = false;
        const nextToken = parsed.next_capture_token;
        if (captureToken && typeof nextToken === 'string' && /^[0-9a-f]{32}$/.test(nextToken)
            && nextToken !== data.get('capture_token')) {
          captureToken.value = nextToken;
          nativeCapture = null;
          ++previewVersion;
          input.value = '';
          barcode.value = '';
          picture.replaceChildren();
          picture.hidden = code.hidden = true;
          saved = false;
          status.textContent += intakeText(" Du kannst direkt weiterscannen.", " You can keep scanning.");
        }
      } else {
        window.location.hash = 'draft-' + lastSaved;
        window.location.reload();
      }
    } catch (_) {
      status.textContent = nativeCapture ? retryNote
        : 'Speicherung nicht bestätigt. Eingabe bleibt erhalten; bitte erneut speichern.';
    } finally {
      delete form.dataset.soAsyncSave;
      uploading = false;
      if (!saved) {
        submit.textContent = nativeCapture ? intakeText("Scan erneut speichern", "Retry saving scan") : initialSubmitLabel;
        lockCapture(false);
      }
    }
  });
})();

function bindIntakeCardControls(root) {
  /* Other actions must not silently discard unsaved edits on a card. */
  root.querySelectorAll('[data-intake-editor]').forEach(editor => {
    const card = editor.closest('article');
    const actions = Array.from(card.querySelectorAll('form:not([data-intake-editor]) button'))
      .filter(button => !button.disabled);
    const note = editor.querySelector('[data-intake-dirty]');
    const initial = new URLSearchParams(new FormData(editor)).toString();
    const update = () => {
      const dirty = initial !== new URLSearchParams(new FormData(editor)).toString();
      editor.dataset.soDirty = dirty ? '1' : '0';
      actions.forEach(button => { button.disabled = dirty; });
      note.hidden = !dirty;
    };
    editor.addEventListener('input', update);
    editor.addEventListener('change', update);
  });

  /* Native browser-only barcode detection. If unsupported, typing still works. */
  root.querySelectorAll('[data-intake-detect]').forEach(button => {
    if (typeof window.BarcodeDetector !== 'function') return;
    const card = button.closest('article');
    const input = card.querySelector('input[name="barcode"]');
    const note = card.querySelector('[data-intake-detect-note]');
    const image = card.querySelector('img');
    button.hidden = false;
    button.addEventListener('click', async () => {
      button.disabled = true;
      const before = input.value;
      try {
        const supported = await window.BarcodeDetector.getSupportedFormats();
        const formats = ['ean_8', 'ean_13', 'upc_a', 'upc_e'].filter(format => supported.includes(format));
        if (!formats.length) throw new Error('no_format');
        await image.decode();
        const rows = await new window.BarcodeDetector({formats}).detect(image);
        const codes = [...new Set(rows.map(row => row.rawValue).filter(value => /^[0-9]{8,14}$/.test(value)))];
        if (input.value !== before) return;
        if (codes.length === 1 && (!before || before === codes[0])) {
          input.value = codes[0];
          input.dispatchEvent(new Event('input', {bubbles: true}));
          note.textContent = 'Code erkannt; bitte im Entwurf speichern.';
        } else {
          note.textContent = codes.length > 0
            ? 'Mehrere oder abweichende Codes gefunden; bitte den passenden Barcode eingeben.'
            : 'Kein Code erkannt; bitte Barcode manuell eingeben.';
        }
      } catch (_) {
        note.textContent = 'Barcode-Erkennung nicht verfügbar; bitte manuell eingeben.';
      } finally {
        button.disabled = false;
      }
    });
  });

}
bindIntakeCardControls(document);
