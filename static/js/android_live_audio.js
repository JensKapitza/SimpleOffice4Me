/* Native Android live audio controls; the desktop streamer keeps its own UI. */
(() => {
  'use strict';
  const get = id => document.getElementById(id);
  const root = get('audio-streamer-app');
  if (!root || window.top !== window) return;
  let attached = false;
  const hints = {
    permission: ['Mikrofonzugriff erlauben. Erst danach startet der Sender.', 'primary'],
    unsupported: ['Dieses Android-Gerät hat keinen passenden Opus-Encoder.', 'warning'],
    'invalid-target': ['Gib zuerst die Empfängeradresse mit Port ein, zum Beispiel 192.168.1.50:5004.', 'warning'],
    'protected-active': ['Stoppe zuerst den geschützten Live-Audio-Modus.', 'warning'],
    'invalid-port': ['Wähle einen RTP-Port zwischen 1024 und 65535.', 'warning'],
  };

  function bind(native) {
    if (!native || attached) return;
    attached = true;
    const status = get('stream-status');
    const address = get('android-receiver-address');
    const receiverPort = get('receiver-port');
    const copyTools = get('android-receiver-copy-tools');
    const receiverChoice = get('android-receiver-choice');
    const copyButton = get('android-receiver-copy');
    const copyManual = get('android-receiver-copy-manual');
    const copyStatus = get('android-receiver-copy-status');
    let shownEndpoints = [];
    let copyRequest = 0;
    const bitrate = get('stream-bitrate');
    const box = get('stream-targets');
    let waitingForPermission = false;
    let manualNotice = false;
    // Updating an unchanged live region would make screen readers repeat it.
    const updateText = (node, text) => {
      if (node.textContent !== text) node.textContent = text;
    };
    const show = (message, kind = 'secondary') => {
      const classes = 'alert alert-' + kind;
      if (status.className !== classes) status.className = classes;
      updateText(status, message);
    };

    const protectedPane = get('android-protected-audio-pane');
    const protectedButton = get('android-protected-audio');
    const protectedStatus = get('android-protected-audio-status');
    function showProtectedReceiver(armed) {
      if (!protectedPane || protectedPane.hidden || !protectedStatus) return;
      const key = armed === true ? 'enabled' : armed === false ? 'disabled' : 'unavailable';
      updateText(protectedStatus, protectedStatus.dataset[key] || '');
    }
    if (protectedPane && protectedButton && typeof native.protectedReceiver === 'function'
        && typeof native.protectedSupported === 'function' && native.protectedSupported()) {
      protectedPane.hidden = false;
      protectedButton.addEventListener('click', event => {
        if (!event.isTrusted || document.hidden) return;
        const csrf = document.querySelector('meta[name=csrf-token]')?.content || '';
        try {
          const result = native.protectedReceiver(csrf);
          if (result === 'ok') return;
          if (result === 'manual-active') {
            manualNotice = true;
            show('Stoppe zuerst den laufenden RTP-Sender bzw. -Empfänger.', 'warning');
            return;
          }
        } catch (_) { /* report only the generic blocked state */ }
        manualNotice = true;
        show('Geschützter Empfang nicht verfügbar. Lokale Android-Sitzung erneut öffnen.', 'warning');
      });
    }

    function receiverEndpoints(state) {
      if (state.platform !== 'android') return [];
      const port = state.receiver?.port;
      if (!state.receiver?.ready || !Number.isInteger(port) || port < 1024 || port > 65535) return [];
      const ips = [...new Set(String(state.local_ipv4 || '').split(',')
        .filter(ip => /^\d{1,3}(?:\.\d{1,3}){3}$/.test(ip) && ip.split('.').every(part => +part <= 255)))].sort();
      return ips.map(ip => ip + ':' + port);
    }

    function updateCopyTools(endpoints) {
      if (!copyTools || !receiverChoice || !copyButton || !copyManual || !copyStatus) return;
      if (shownEndpoints.join(',') === endpoints.join(',')) return;
      const previous = receiverChoice.value;
      shownEndpoints = endpoints;
      copyRequest += 1;
      receiverChoice.replaceChildren(...endpoints.map(endpoint => new Option(endpoint, endpoint)));
      receiverChoice.value = endpoints.includes(previous) ? previous : endpoints[0] || '';
      copyTools.hidden = !endpoints.length;
      copyManual.hidden = true;
      copyManual.value = '';
      updateText(copyStatus, '');
    }

    function currentEndpoints() {
      try { return receiverEndpoints(native.status() || {}); }
      catch (_) { return []; }
    }

    function copyStillCurrent(request, selected) {
      if (request !== copyRequest || document.hidden) return false;
      const endpoints = currentEndpoints();
      updateCopyTools(endpoints);
      return request === copyRequest && endpoints.includes(selected) && receiverChoice.value === selected;
    }

    if (receiverChoice && copyManual && copyStatus) receiverChoice.addEventListener('change', () => {
      copyRequest += 1;
      copyManual.hidden = true;
      copyManual.value = '';
      updateText(copyStatus, '');
    });
    if (copyButton && receiverChoice && copyManual && copyStatus) copyButton.addEventListener('click', async event => {
      if (!event.isTrusted || document.hidden) return;
      const selected = receiverChoice.value;
      const endpoints = currentEndpoints();
      updateCopyTools(endpoints);
      if (!selected || !endpoints.includes(selected)) return;
      const request = ++copyRequest;
      copyManual.hidden = true;
      copyManual.value = '';
      try {
        await navigator.clipboard.writeText(selected);
        if (copyStillCurrent(request, selected)) updateText(copyStatus, copyStatus.dataset.copied);
      } catch (_) {
        if (!copyStillCurrent(request, selected)) return;
        copyManual.value = selected;
        copyManual.hidden = false;
        copyManual.focus();
        copyManual.select();
        updateText(copyStatus, copyStatus.dataset.manual);
      }
    });

    function render() {
      if (document.hidden) return;
      let state;
      try { state = native.status(); }
      catch (_) {
        showProtectedReceiver(null);
        updateCopyTools([]);
        if (!waitingForPermission) show('Android-Audiostatus ist nicht verfügbar.', 'warning');
        return;
      }
      if (!state || state.platform !== 'android') {
        showProtectedReceiver(null);
        updateCopyTools([]);
        return;
      }
      showProtectedReceiver(state.protected_receiver_armed);
      if (waitingForPermission) return;
      const rx = state.receiver;
      const tx = state.sender;
      if (address) {
        const endpoints = receiverEndpoints(state);
        updateCopyTools(endpoints);
        updateText(address, endpoints.length
          ? 'Empfängeradresse für das andere Gerät: ' + endpoints.join(' oder ')
          : rx?.ready ? 'Keine Geräteadresse verfügbar. Prüfe WLAN oder Android-Hotspot.'
            : 'Starte den Empfänger. Dann steht hier die Adresse für das andere Gerät.');
      }
      if (manualNotice) return;
      if (state.last_error) { show(state.last_error, 'danger'); return; }
      const sender = tx?.ready ? 'Mikrofon wird übertragen' : tx?.running ? 'Sender startet …' : 'Sender aus';
      const route = rx?.output_route ? ' (' + rx.output_route + ')' : ' (Ausgabegerät nicht erkannt)';
      const receiver = rx?.output ? 'Audiodaten an Android-Ausgabe übergeben' + route
        : rx?.decoding ? 'Audio dekodiert. Ausgabe noch nicht bestätigt.'
          : rx?.receiving ? 'RTP-Pakete kommen an. Noch kein dekodiertes Audio.'
            : rx?.ready ? 'Empfänger wartet auf Audio' : rx?.running ? 'Empfänger startet …' : 'Empfänger aus';
      show((state.protected_receiver_armed === true ? 'RTP: ' : '') + sender + ' · ' + receiver);
    }

    const backend = get('capture-backend');
    if (backend) {
      if (!Array.from(backend.options).some(option => option.value === 'android'))
        backend.prepend(new Option('Android · automatisch', 'android'));
      backend.value = 'android';
      backend.disabled = true;
    }
    const source = get('capture-source');
    if (source) { source.value = 'Android Systemmikrofon'; source.readOnly = true; }
    const speaker = get('speaker-device');
    if (speaker) { speaker.value = 'Android Systemausgabe'; speaker.readOnly = true; }
    for (const id of ['sender-start', 'sender-stop', 'receiver-start', 'receiver-stop', 'android-audio-test']) {
      const button = get(id);
      if (button) button.disabled = false;
    }
    const virtual = get('virtual-microphone');
    if (virtual) { virtual.checked = false; virtual.disabled = true; }

    function targets() {
      const rows = box.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
      if (!rows.length || rows.length > 16) return null;
      const matches = rows.map(line => line.match(/^([^\s]+):(\d{1,5})$/));
      if (matches.some(match => !match || +match[2] < 1024 || +match[2] > 65535)) return null;
      return matches.map(match => ({host: match[1].replace(/^\[|\]$/g, ''), port: Number(match[2])}));
    }

    document.addEventListener('click', event => {
      const button = event.target?.closest?.('#sender-start,#sender-stop,#receiver-start,#receiver-stop,#android-audio-test');
      if (!button || !event.isTrusted) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      let result;
      waitingForPermission = false;
      manualNotice = false;
      try {
        if (button.id === 'sender-start') {
          const selected = targets();
          result = selected ? native.startSender(selected, Number(bitrate.value || 64)) : 'invalid-target';
        } else if (button.id === 'sender-stop') result = native.stopSender();
        else if (button.id === 'receiver-start') result = native.startReceiver(Number(receiverPort.value || 5004));
        else if (button.id === 'receiver-stop') result = native.stopReceiver();
        else result = native.testTone();
      } catch (_) {
        result = 'runtime-error';
      }
      if (result !== 'ok') {
        waitingForPermission = result === 'permission';
        manualNotice = true;
        show(...(hints[result] || ['Android-Audioaktion nicht verfügbar.', 'danger']));
        if (result === 'invalid-target') box.focus();
      } else if (button.id === 'android-audio-test') {
        manualNotice = true;
        show('Lokaler Testton angefordert. Falls du nichts hörst, prüfe Medienlautstärke und Bluetooth-Ausgabe.');
      } else render();
    }, true);

    window.addEventListener('simpleoffice:native-audio-status', event => {
      waitingForPermission = false;
      manualNotice = Boolean(event.detail?.message);
      if (manualNotice) show(String(event.detail.message), 'danger');
      else render();
    });
    render();
    window.setInterval(render, 1500);
  }

  window.SimpleOfficeAndroidLiveAudio = Object.freeze({bind});
  window.addEventListener('simpleoffice:native-audio-ready', () => bind(window.SimpleOfficeNativeAudio));
  bind(window.SimpleOfficeNativeAudio);
})();
