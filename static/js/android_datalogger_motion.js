/* User-initiated local preview only. Saving remains a normal explicit form. */
(() => {
  'use strict';
  const root = document.querySelector('[data-android-motion]');
  if (!root || window.top !== window) return;
  const csrf = root.querySelector('[data-motion-csrf]').value;
  const status = root.querySelector('[data-motion-status]');
  const buttons = Array.from(root.querySelectorAll('[data-motion-kind]'));
  const form = root.querySelector('[data-motion-save]');
  const channel = form?.elements.namedItem('channel_id');
  const save = form?.querySelector('button[type="submit"]');
  const definitions = new Map(buttons.map(b => [b.dataset.motionKind, {
    unit: b.dataset.unit, minimum: Number(b.dataset.minimum), maximum: Number(b.dataset.maximum),
  }]));
  const labels = Array.from(root.querySelectorAll('[data-motion-availability]'));
  const reconnect = root.querySelector('[data-motion-reconnect]');
  const responseDeadlineMs = 9000;
  let binding, pending, preview, responseTimer;
  const defaultText = status.textContent;
  const show = text => { status.textContent = text; };
  function resetValue() {
    preview = undefined;
    if (!form) return;
    form.elements.namedItem('kind').value = '';
    form.elements.namedItem('value').value = '';
    channel.disabled = true;
    channel.value = '';
    save.disabled = true;
  }
  function buttonsReady() {
    for (const b of buttons) b.disabled = !binding?.available.has(b.dataset.motionKind) || Boolean(pending);
    for (const label of labels) label.textContent = !binding ? '' :
      (binding.available.has(label.dataset.motionAvailability) ? 'Verfügbar' : 'Nicht verfügbar');
  }
  function finishPending() {
    window.clearTimeout(responseTimer);
    responseTimer = undefined;
    pending = undefined;
  }
  function clear() {
    binding = undefined;
    finishPending();
    reconnect.hidden = true;
    resetValue();
    buttonsReady();
    show(defaultText);
  }
  function updateSave() {
    if (save) save.disabled = !preview || channel.selectedOptions[0]?.dataset.unit !== definitions.get(preview)?.unit;
  }
  for (const b of buttons) b.addEventListener('click', e => {
    if (!e.isTrusted || document.hidden || !binding || pending || b.disabled) return;
    resetValue();
    pending = b.dataset.motionKind;
    buttonsReady();
    show('Einzelmessung wird gelesen …');
    responseTimer = window.setTimeout(() => {
      // Burn the old page binding. Late replies cannot be mistaken for a new
      // reading; explicit reload obtains a fresh binding from the APK.
      clear();
      reconnect.hidden = false;
      show('Keine Antwort von Android. Lade die Messseite neu.');
    }, responseDeadlineMs);
    try {
      if (window.SimpleOfficeAndroid.requestMotion(binding.token, binding.nonce, pending, csrf) === 'pending') return;
    } catch (_unavailable) {}
    finishPending();
    buttonsReady();
    show('Messung konnte nicht gestartet werden.');
  });
  channel?.addEventListener('change', updateSave);
  form?.addEventListener('submit', e => {
    if (!e.isTrusted || !binding || document.hidden || save.disabled) {
      e.preventDefault();
      return;
    }
    save.disabled = true;
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden) clear(); });
  window.addEventListener('pagehide', clear);
  window.SimpleOfficeAndroidMotion = Object.freeze({
    bind(token, nonce, acceleration, angularSpeed, sensorKeys) {
      if (document.hidden) return;
      clear();
      const fallback = [acceleration && 'acceleration', angularSpeed && 'angular_speed'];
      const available = new Set((Array.isArray(sensorKeys) ? sensorKeys : fallback).filter(k => definitions.has(k)));
      binding = {token, nonce, available};
      buttonsReady();
      show(available.size ? available.size + ' Sensoren auf diesem Gerät verfügbar.'
        : 'Keiner der unterstützten Sensoren ist auf diesem Gerät verfügbar.');
    },
    clear,
    result(nonce, kind, outcome, value) {
      if (!binding || binding.nonce !== nonce || kind !== pending || document.hidden) return;
      finishPending();
      buttonsReady();
      const def = definitions.get(kind);
      if (outcome !== 'captured' || !def || !Number.isFinite(value) || value < def.minimum || value > def.maximum) {
        show(outcome === 'blocked' ? 'Sitzung oder Berechtigung ist nicht mehr gültig.'
          : 'Kein frischer Messwert. Starte bei Bedarf eine neue Einzelmessung.');
        return;
      }
      show(new Intl.NumberFormat('de-DE', {maximumFractionDigits: 4}).format(value) + ' ' + def.unit
          + ' · Noch nicht gespeichert.');
      if (form) {
        preview = kind;
        form.elements.namedItem('kind').value = kind;
        form.elements.namedItem('value').value = String(value);
        for (const o of channel.options) if (o.value) o.disabled = o.dataset.unit !== def.unit;
        channel.disabled = false;
      }
    }
  });
})();
