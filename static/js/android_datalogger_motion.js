/* Explicit single measurements and foreground recording into an existing channel. */
(() => {
  'use strict';
  const root = document.querySelector('[data-android-motion]');
  if (!root || window.top !== window) return;
  const find = selector => root.querySelector(selector);
  const csrf = find('[data-motion-csrf]').value;
  const status = find('[data-motion-status]');
  const buttons = Array.from(root.querySelectorAll('[data-motion-kind]'));
  const form = find('[data-motion-save]');
  const channel = form.elements.namedItem('channel_id');
  const save = form.querySelector('button[type="submit"]');
  const definitions = new Map(buttons.map(b => [b.dataset.motionKind, {
    unit: b.dataset.unit, name: b.textContent.trim().replace(/\s*\([^)]*\)$/, ''),
    minimum: Number(b.dataset.minimum), maximum: Number(b.dataset.maximum),
  }]));
  const labels = Array.from(root.querySelectorAll('[data-motion-availability]'));
  const reconnect = find('[data-motion-reconnect]');
  const newChannel = find('[data-motion-new-channel]');
  const create = find('[data-motion-create]');
  const name = find('#motion-new-channel-name');
  const unitHint = find('[data-motion-create-unit]');
  const recording = find('[data-motion-series]');
  const runButton = find('[data-motion-run]');
  const stopButton = find('[data-motion-stop]');
  const interval = find('[data-motion-interval]');
  const seriesStatus = find('[data-motion-series-status]');
  const keepAwake = find('[data-motion-keep-awake]');
  const awakeStatus = find('[data-motion-awake-status]');
  const screenSupported = () => typeof window.SimpleOfficeAndroid?.requestMotionHoldingScreen === 'function'
    && typeof window.SimpleOfficeAndroid?.releaseMotionScreen === 'function';
  let nextScreenSeries = 0;
  const openChannel = find('[data-motion-open-channel]');
  const historyChannel = find('[data-motion-history-channel]');
  const defaultText = status.textContent;
  const show = text => { status.textContent = text; };
  const formatted = (value, unit) => new Intl.NumberFormat('de-DE', {maximumFractionDigits: 4}).format(value) + ' ' + unit;
  const isChannelId = value => /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value);
  let binding, pending, selected, preview, responseTimer, series, createInFlight, writeInFlight;

  function resetValue() {
    preview = undefined;
    form.elements.namedItem('kind').value = '';
    form.elements.namedItem('value').value = '';
    form.elements.namedItem('captured_at_ms').value = '';
  }

  function matchingChannel() {
    return isChannelId(channel.value) && channel.selectedOptions[0]?.dataset.unit === definitions.get(selected)?.unit;
  }

  function updateControls() {
    const busy = Boolean(pending || series || createInFlight || writeInFlight);
    for (const b of buttons) {
      b.disabled = !binding?.available.has(b.dataset.motionKind) || busy;
      b.setAttribute('aria-pressed', String(b.dataset.motionKind === selected));
    }
    for (const label of labels) label.textContent = !binding ? '' :
      (binding.available.has(label.dataset.motionAvailability) ? 'Verfügbar' : 'Nicht verfügbar');
    const chosen = Boolean(binding && selected);
    channel.disabled = !chosen || busy;
    save.disabled = !chosen || busy || !preview || !matchingChannel();
    newChannel.hidden = !chosen;
    name.disabled = create.disabled = !chosen || busy;
    recording.hidden = !chosen;
    interval.disabled = !chosen || busy;
    runButton.disabled = !chosen || busy || !matchingChannel();
    stopButton.disabled = !series;
    keepAwake.disabled = !screenSupported() || !chosen || busy;
    openChannel.hidden = !matchingChannel() || Boolean(series || pending);
    historyChannel.disabled = openChannel.hidden;
    historyChannel.value = openChannel.hidden ? '' : channel.value;
  }

  function finishPending() {
    window.clearTimeout(responseTimer);
    responseTimer = undefined;
    pending = undefined;
  }

  function releaseScreen(run) {
    if (!binding || !run.screenId) return;
    try {
      window.SimpleOfficeAndroid.releaseMotionScreen(binding.token, binding.nonce, run.screenId);
    } catch (_closed) {
      // The native page drops its bounded screen lease on pause or navigation.
    }
  }

  function stopSeries(message, {abortWrite = false} = {}) {
    const stopped = series;
    if (!stopped) return;
    series = undefined;
    releaseScreen(stopped);
    awakeStatus.textContent = '';
    window.clearTimeout(stopped.timer);
    if (abortWrite) stopped.write?.abort();
    seriesStatus.textContent = message;
    updateControls();
  }

  function clear() {
    stopSeries('Dauermessung wurde beim Verlassen der Ansicht gestoppt.', {abortWrite: true});
    binding = undefined;
    selected = undefined;
    keepAwake.checked = false;
    awakeStatus.textContent = screenSupported() ? '' : 'Bildschirm-Wachhalten braucht eine aktuelle Android-APK.';
    createInFlight?.abort();
    createInFlight = undefined;
    writeInFlight?.abort();
    writeInFlight = undefined;
    finishPending();
    reconnect.hidden = true;
    channel.value = '';
    resetValue();
    updateControls();
    show(defaultText);
  }

  function choose(kind) {
    if (selected === kind) return;
    selected = kind;
    channel.value = '';
    name.value = '';
    const def = definitions.get(kind);
    name.placeholder = def.name;
    unitHint.textContent = 'Einheit: ' + def.unit;
    seriesStatus.textContent = '';
    for (const o of channel.options) if (o.value) o.disabled = o.dataset.unit !== def.unit;
  }

  function requestReading(kind, run) {
    if (!binding?.available.has(kind) || document.hidden || pending) return;
    const request = {kind, run};
    pending = request;
    updateControls();
    show(run ? 'Dauermessung: Messwert wird gelesen …' : 'Einzelmessung wird gelesen …');
    responseTimer = window.setTimeout(() => {
      if (pending !== request) return;
      clear();
      reconnect.hidden = false;
      show('Keine Antwort von Android. Lade die Messseite neu.');
    }, 9000);
    try {
      const bridge = window.SimpleOfficeAndroid;
      const result = run?.screenId
        ? bridge.requestMotionHoldingScreen(binding.token, binding.nonce, kind, csrf, run.screenId)
        : bridge.requestMotion(binding.token, binding.nonce, kind, csrf);
      if (result === 'pending') return;
    } catch (_unavailable) {
      // The WebView callback is optional outside the APK.
    }
    if (pending !== request) return;
    finishPending();
    stopSeries('Gestoppt: Messung konnte nicht gestartet werden.');
    updateControls();
    show('Messung konnte nicht gestartet werden.');
  }

  for (const b of buttons) b.addEventListener('click', event => {
    if (!event.isTrusted || document.hidden || !binding || b.disabled) return;
    resetValue();
    choose(b.dataset.motionKind);
    requestReading(selected);
  });

  async function submitFields(url, fields, controller, expectedStatus) {
    const timer = window.setTimeout(() => controller.abort(), 9000);
    try {
      const response = await fetch(url, {
        method: 'POST', credentials: 'same-origin', redirect: 'error', cache: 'no-store', signal: controller.signal,
        headers: {'Accept': 'application/json'},
        body: new URLSearchParams({...fields, _csrf_token: csrf}),
      });
      if (response.status !== expectedStatus) throw new Error('request not confirmed');
      return expectedStatus === 201 ? await response.json() : undefined;
    } finally {
      window.clearTimeout(timer);
    }
  }

  create.addEventListener('click', async event => {
    if (!event.isTrusted || create.disabled || document.hidden) return;
    const owner = binding;
    const kind = selected;
    const controller = new AbortController();
    createInFlight = controller;
    updateControls();
    try {
      const added = await submitFields(root.dataset.createChannelUrl, {kind, name: name.value}, controller, 201);
      if (binding !== owner || selected !== kind || document.hidden) return;
      if (!isChannelId(added.channel_id) || added.unit !== definitions.get(kind).unit || typeof added.name !== 'string')
        throw new Error('invalid channel');
      const option = new Option(added.name + ' (' + added.unit + ')', added.channel_id);
      option.dataset.unit = added.unit;
      channel.add(option);
      channel.value = added.channel_id;
      name.value = '';
      seriesStatus.textContent = 'Messkanal angelegt und ausgewählt. Der Messwert ist noch nicht gespeichert.';
    } catch (_failed) {
      if (binding === owner) seriesStatus.textContent = 'Anlegen nicht bestätigt. Prüfe den Datenlogger, bevor du es wiederholst.';
    } finally {
      if (createInFlight === controller) createInFlight = undefined;
      updateControls();
    }
  });

  function tick(run) {
    if (series !== run || !binding || document.hidden) return;
    run.started = performance.now();
    requestReading(run.kind, run);
  }

  async function record(run, value, capturedAt) {
    if (series !== run || !binding || document.hidden) return;
    const controller = new AbortController();
    run.write = writeInFlight = controller;
    try {
      await submitFields(form.action, {
        channel_id: run.channel, kind: run.kind, value: String(value),
        ...(capturedAt ? {captured_at_ms: String(capturedAt)} : {}),
      }, run.write, 204);
      run.count += 1;
    } catch (_failed) {
      if (series === run) stopSeries('Gestoppt: Speichern nicht bestätigt. Prüfe den Messverlauf.');
      return;
    } finally {
      run.write = undefined;
      if (writeInFlight === controller) writeInFlight = undefined;
      updateControls();
    }
    if (series !== run) return;
    seriesStatus.textContent = 'Dauermessung läuft. Gespeichert: ' + run.count + '.';
    show(formatted(value, definitions.get(run.kind).unit) + ' · Gespeichert.');
    scheduleTick(run);
  }

  function scheduleTick(run) {
    run.timer = window.setTimeout(() => tick(run), Math.max(0, run.ms - (performance.now() - run.started)));
  }

  runButton.addEventListener('click', event => {
    if (!event.isTrusted || runButton.disabled || document.hidden || !matchingChannel()) return;
    const intervalSeconds = Number(interval.value);
    if (![5, 15, 60].includes(intervalSeconds)) return;
    resetValue();
    series = {kind: selected, channel: channel.value, ms: intervalSeconds * 1000, count: 0};
    seriesStatus.textContent = 'Dauermessung läuft. Gespeichert: 0.';
    if (keepAwake.checked && screenSupported()) {
      series.screenId = ++nextScreenSeries;
      awakeStatus.textContent = 'Bildschirm-Wachhalten wird angefragt …';
    }
    tick(series);
  });

  stopButton.addEventListener('click', event => {
    if (!event.isTrusted || !series) return;
    const suffix = series.write ? ' Eine bereits gesendete Messung kann noch gespeichert werden.' : '';
    stopSeries('Dauermessung gestoppt. Bestätigt gespeichert: ' + series.count + '.' + suffix);
  });

  channel.addEventListener('change', updateControls);
  form.addEventListener('submit', event => {
    if (!event.isTrusted || !binding || document.hidden || save.disabled) {
      event.preventDefault();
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
      updateControls();
      show(available.size ? available.size + ' Sensoren auf diesem Gerät verfügbar.'
        : 'Keiner der unterstützten Sensoren ist auf diesem Gerät verfügbar.');
    },
    clear,
    screenState(nonce, screenId, held) {
      if (document.hidden || binding?.nonce !== nonce || !series?.screenId || series.screenId !== screenId) return;
      awakeStatus.textContent = held === true ? 'Bildschirm bleibt während dieser sichtbaren Messung an.'
        : 'Bildschirm kann wieder ausgehen. Die Messung läuft nur bei sichtbarer Ansicht.';
    },
    result(nonce, kind, outcome, value, capturedAt) {
      if (!binding || binding.nonce !== nonce || kind !== pending?.kind || document.hidden) return;
      const run = pending.run;
      finishPending();
      updateControls();
      if (run && series !== run) return;
      const def = definitions.get(kind);
      if (outcome === 'waiting_change') {
        show('Kein neuer Messwert. Android hat nur den letzten bekannten Zustand gemeldet.');
        if (run) {
          seriesStatus.textContent = 'Warte auf Änderung. Gespeichert: ' + run.count + '.';
          scheduleTick(run);
        }
        return;
      }
      const invalidTime = capturedAt != null && (!Number.isSafeInteger(capturedAt)
        || capturedAt < 1_000_000_000_000 || capturedAt >= 10_000_000_000_000);
      if (outcome !== 'captured' || invalidTime || !def || !Number.isFinite(value) || value < def.minimum || value > def.maximum) {
        stopSeries('Gestoppt: Kein frischer Messwert.');
        show(outcome === 'blocked' ? 'Sitzung oder Berechtigung ist nicht mehr gültig.'
          : 'Kein frischer Messwert. Starte bei Bedarf eine neue Einzelmessung.');
        return;
      }
      if (run) { void record(run, value, capturedAt); return; }
      show(formatted(value, def.unit) + ' · Noch nicht gespeichert.');
      preview = kind;
      form.elements.namedItem('kind').value = kind;
      form.elements.namedItem('value').value = String(value);
      form.elements.namedItem('captured_at_ms').value = capturedAt == null ? '' : String(capturedAt);
      updateControls();
    }
  });
})();
