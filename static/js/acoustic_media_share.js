/* Quick Share media transport. No request, upload or implicit import. */
(() => {
  'use strict';
  const panel = document.querySelector('[data-acoustic-media]');
  const codec = window.AcousticMediaCodec;
  if (!panel || !codec) return;
  const get = name => panel.querySelector('[data-media-' + name + ']');
  const file = get('file'), band = get('band'), repeat = get('repeat');
  const send = get('send'), receive = get('receive'), stop = get('stop');
  const prepare = get('prepare'), budgetTarget = get('target'), outgoing = get('outgoing');
  const resume = get('resume'), discard = get('discard'), retained = get('retained');
  const budget = get('budget'), status = get('status'), progress = get('progress');
  const save = get('save'), image = get('preview'), audio = get('audio');
  const emptyPreview = image.src, emptyOutgoing = outgoing.src;
  const german = document.documentElement.lang !== 'en';
  const msg = (de, en) => german ? de : en;
  let active = null, objectUrl = null, previewFile = null, preparing = false, verified = null;
  let partial = null, partialExpiry = null, previewUrl = null, previewDimensions = '';
  let preparationRevision = 0;
  const contextType = window.AudioContext || window.webkitAudioContext;

  function update() {
    const chosen = previewFile || file.files[0], size = chosen?.size ?? 0;
    const valid = size > 0 && size <= codec.LIMIT;
    send.disabled = Boolean(active) || preparing || !valid;
    receive.disabled = Boolean(active) || preparing;
    stop.disabled = !active;
    resume.hidden = discard.hidden = retained.hidden = !partial || Boolean(active);
    resume.disabled = discard.disabled = preparing || Boolean(active);
    retained.textContent = partial ? msg(
      `${partial.parts.size} / ${partial.first.count} Blöcke im Speicher. Zum Fortsetzen dieselbe Datei erneut senden.`,
      `${partial.parts.size} / ${partial.first.count} blocks in memory. Resend the same file to resume.`) : '';
    file.disabled = band.disabled = repeat.disabled = budgetTarget.disabled = Boolean(active) || preparing;
    const source = file.files[0];
    prepare.disabled = Boolean(active) || preparing || !source || source.size > 24 * 1024 * 1024
      || !['image/jpeg', 'image/png', 'image/webp'].includes(source.type);
    const seconds = valid ? Math.ceil(codec.duration(size, Number(repeat.value))) : 0;
    budget.textContent = !chosen ? '' : valid
      ? (previewFile ? previewDimensions + ' · ' : '') + msg(`${size} Byte · ca. ${seconds} Sekunden Signal`, `${size} bytes · about ${seconds} seconds of sound`)
      : msg('Datei zu groß oder leer. Wähle eine Vorschau bis 16 KiB.', 'File empty or too large. Choose a preview up to 16 KiB.');
  }

  function clearResult() {
    for (const element of [save, image, audio]) element.hidden = true;
    save.removeAttribute('download');
    save.removeAttribute('href');
    image.src = emptyPreview; audio.removeAttribute('src');
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = null;
    verified = null;
  }

  function forgetPartial() {
    clearTimeout(partialExpiry);
    partial = null;
  }

  function storePartial(assembly) {
    if (!assembly?.first || !assembly.parts.size || assembly.parts.size >= assembly.first.count) return;
    forgetPartial();
    partial = assembly;
    partialExpiry = setTimeout(() => { forgetPartial(); update(); }, 15 * 60 * 1000);
  }

  function finish(op, result, keepPartial = false) {
    if (active !== op) return;
    active = null;
    clearTimeout(op.deadline); clearInterval(op.clock);
    if (op.processor) op.processor.onaudioprocess = null;
    for (const node of [op.processor, op.input, op.silent]) node?.disconnect();
    for (const source of op.sources) {
      source.onended = null;
      try { source.stop(); } catch { /* Already stopped. */ }
      source.disconnect();
    }
    op.sources.clear();
    op.stream?.getTracks().forEach(track => {
      if (op.trackEnded) track.removeEventListener('ended', op.trackEnded);
      track.stop();
    });
    if (op.ctx && op.ctx.state !== 'closed') op.ctx.close().catch(() => {});
    status.textContent = result;
    if (keepPartial) storePartial(op.assembly);
    update();
  }

  function begin() {
    document.querySelector('[data-acoustic-stop]')?.click();
    const op = {sources: new Set()};
    active = op;
    progress.value = 0;
    progress.hidden = true;
    status.textContent = '';
    update();
    return op;
  }

  function failure(op, error, keepPartial = false) {
    const key = error?.message;
    finish(op, key === 'format'
      ? msg('JPEG, PNG, WebP, MP3 oder Ogg auswählen.', 'Choose JPEG, PNG, WebP, MP3 or Ogg.')
      : key === 'rate'
        ? msg('Dieses Audiogerät unterstützt das Band nicht. Auf beiden Geräten Hörbar wählen.',
            'This audio device does not support this band. Choose Audible on both devices.')
        : error?.name === 'NotAllowedError'
          ? msg('Mikrofonzugriff wurde nicht erlaubt.', 'Microphone access was not allowed.')
          : msg('Übertragung fehlgeschlagen. Keine ungeprüfte Datei wurde gespeichert.',
              'Transfer failed. No unverified file was saved.'), keepPartial);
  }

  function supported() {
    if (contextType && window.crypto?.subtle) return true;
    status.textContent = msg('Audio und eine sichere Seite (HTTPS oder lokale App) sind erforderlich.',
      'Audio and a secure page (HTTPS or the local app) are required.');
    return false;
  }

  function schedulePackets(op, frames, profile, repetitions) {
    let nextAt = op.ctx.currentTime + .12, cursor = 0;
    const total = frames.length * repetitions;
    const seconds = profile.packetSamples / profile.rate;
    progress.hidden = false;
    progress.max = total;
    function schedule() {
      if (active !== op) return;
      if (op.ctx.currentTime > nextAt + .04 && cursor < total) {
        finish(op, msg('Audio wurde unterbrochen. Bitte App geöffnet lassen und erneut senden.',
          'Audio was interrupted. Leave the app open and send again.'));
        return;
      }
      while (cursor < total && nextAt < op.ctx.currentTime + 1.5) {
        const samples = codec.wave(frames[Math.floor(cursor / repetitions)], profile);
        const buffer = op.ctx.createBuffer(1, samples.length, profile.rate);
        buffer.getChannelData(0).set(samples);
        const source = op.ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(op.ctx.destination);
        const last = ++cursor === total;
        op.sources.add(source);
        source.onended = () => {
          source.disconnect(); op.sources.delete(source);
          if (active !== op) return;
          progress.value++;
          if (last) finish(op, msg('Signal gesendet. Beim Empfänger auf „Datei geprüft“ warten.',
            'Sound sent. Wait for the receiver to confirm the file was verified.'));
        };
        source.start(nextAt);
        nextAt += seconds;
      }
    }
    // Later timer callbacks run outside the send handler's try/catch.
    op.clock = setInterval(() => {
      try { schedule(); }
      catch (error) { failure(op, error); }
    }, 150);
    op.deadline = setTimeout(() => failure(op), Math.ceil(total * seconds * 1000) + 6000);
    schedule();
  }

  send.addEventListener('click', async () => {
    if (active || preparing || !supported()) return;
    const chosen = previewFile || file.files[0], selectedBand = band.value, repetitions = Number(repeat.value);
    if (!chosen || chosen.size < 1 || chosen.size > codec.LIMIT) return;
    const op = begin();
    try {
      op.ctx = new contextType();
      await op.ctx.resume();
      if (active !== op) return;
      const profile = codec.profile(op.ctx.sampleRate, selectedBand);
      const frames = await codec.frames(new Uint8Array(await chosen.arrayBuffer()));
      if (active !== op) return;
      status.textContent = msg('Datei wird per Ton gesendet …', 'Sending the file by sound …');
      schedulePackets(op, frames, profile, repetitions);
    } catch (error) { failure(op, error); }
  });

  function showResult(result) {
    verified = result;
    objectUrl = URL.createObjectURL(new Blob([result.bytes], {type: result.mime}));
    const preview = result.mime.startsWith('image/') ? image : audio;
    preview.src = objectUrl;
    preview.hidden = false;
    save.href = objectUrl;
    save.download = result.name;
    save.hidden = false;
  }

  function listen(op, profile) {
    const decoder = new codec.Decoder(profile), assembly = op.assembly;
    if (assembly.first) {
      progress.hidden = false;
      progress.max = assembly.first.count;
      progress.value = assembly.parts.size;
    }
    function onPacket(frame) {
      if (active !== op || op.finishing || !assembly.matches(frame)) return;
      assembly.add(frame);
      if (!op.synced) {
        op.synced = true;
        clearTimeout(op.deadline);
        const maxSeconds = frame.count * 2 * profile.packetSamples / profile.rate + 15;
        op.deadline = setTimeout(() => finish(op,
          msg('Datei unvollständig. Du kannst denselben Empfang fortsetzen.', 'File incomplete. You can resume the same transfer.'), true), maxSeconds * 1000);
        progress.hidden = false;
        progress.max = frame.count;
        status.textContent = msg('Dateiblöcke werden empfangen …', 'Receiving file blocks …');
      }
      progress.value = assembly.parts.size;
      if (assembly.parts.size === frame.count) {
        op.finishing = true;
        assembly.finish().then(result => {
          if (active !== op) return;
          showResult(result);
          finish(op, msg('Datei geprüft. Du kannst sie speichern.', 'File verified. You can save it.'));
        }).catch(error => failure(op, error));
      }
    }
    op.input = op.ctx.createMediaStreamSource(op.stream);
    op.processor = op.ctx.createScriptProcessor(2048, 1, 1);
    op.silent = op.ctx.createGain();
    op.silent.gain.value = 0;
    op.processor.onaudioprocess = event => {
      if (active !== op || op.finishing) return;
      try { decoder.push(event.inputBuffer.getChannelData(0), onPacket); }
      catch (error) { failure(op, error, true); }
    };
    op.input.connect(op.processor);
    op.processor.connect(op.silent);
    op.silent.connect(op.ctx.destination);
    op.deadline = setTimeout(() => finish(op,
      msg('Kein passendes Signal erkannt. Dasselbe Band und dieselbe Datei wählen.',
        'No matching signal. Choose the same band and the same file.'), true), 45_000);
    status.textContent = msg('Mikrofon bereit. Jetzt am anderen Gerät senden.', 'Microphone ready. Send from the other device now.');
  }

  async function startReceiving(continueTransfer) {
    if (active || preparing || !supported()) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      status.textContent = msg('Mikrofon nicht verfügbar.', 'Microphone unavailable.');
      return;
    }
    const selectedBand = band.value;
    if (continueTransfer && !partial) return;
    const assembly = continueTransfer ? partial : new codec.Assembly();
    forgetPartial();
    clearResult();
    const op = begin();
    op.assembly = assembly;
    status.textContent = msg('Mikrofonzugriff wird angefordert …', 'Requesting microphone access …');
    try {
      op.ctx = new contextType();
      const resumed = op.ctx.resume();
      resumed.catch(() => {});
      op.stream = await navigator.mediaDevices.getUserMedia({
        audio: {channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: false}, video: false,
      });
      if (active !== op) { op.stream.getTracks().forEach(track => track.stop()); return; }
      const tracks = op.stream.getTracks();
      op.trackEnded = () => finish(op,
        msg('Mikrofonverbindung unterbrochen. Starte den Empfang erneut.', 'Microphone disconnected. Start receiving again.'), true);
      for (const track of tracks) track.addEventListener('ended', op.trackEnded, {once: true});
      if (!tracks.length || tracks.some(track => track.readyState === 'ended')) { op.trackEnded(); return; }
      await resumed;
      if (active === op) listen(op, codec.profile(op.ctx.sampleRate, selectedBand));
    } catch (error) {
      if (active === op) { storePartial(op.assembly); failure(op, error); }
    }
  }
  receive.addEventListener('click', () => startReceiving(false));
  resume.addEventListener('click', () => startReceiving(true));
  discard.addEventListener('click', () => {
    forgetPartial();
    status.textContent = msg('Teilblöcke verworfen.', 'Partial blocks discarded.');
    update();
  });

  save.addEventListener('click', event => {
    const native = window.SimpleOfficeAcousticMedia;
    if (!verified || typeof native?.save !== 'function') return;
    event.preventDefault();
    try { native.save(verified.mime, btoa(String.fromCharCode(...verified.bytes))); }
    catch {
      status.textContent = msg('Android-Dateiverwaltung konnte nicht geöffnet werden.',
        'Android Files could not be opened.');
    }
  });

  stop.addEventListener('click', () => { if (active) finish(active, msg('Gestoppt.', 'Stopped.'), true); });
  async function reduceImage(source, limit) {
    const bitmap = await createImageBitmap(source);
    try {
      const canvas = document.createElement('canvas'), context = canvas.getContext('2d');
      for (const edge of [480, 360, 240, 160, 112, 80, 56, 32]) {
        const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        context.fillStyle = '#fff';
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        for (const quality of [.78, .56, .38]) {
          for (const mime of ['image/webp', 'image/jpeg']) {
            const candidate = await new Promise(resolve => canvas.toBlob(resolve, mime, quality));
            if (!candidate || candidate.type !== mime || candidate.size < 1 || candidate.size > limit) continue;
            const actual = codec.mediaType(new Uint8Array(await candidate.arrayBuffer()));
            if (actual?.[0] === mime) return {file: candidate, dimensions: canvas.width + ' × ' + canvas.height};
          }
        }
      }
      throw Error('size');
    } finally { bitmap.close(); }
  }

  function clearOutgoing() {
    outgoing.hidden = true;
    outgoing.src = emptyOutgoing;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = null;
    previewFile = null;
    previewDimensions = '';
  }

  prepare.addEventListener('click', async () => {
    if (prepare.disabled) return;
    const source = file.files[0];
    const revision = ++preparationRevision;
    preparing = true;
    update();
    try {
      const selected = budgetTarget.value;
      const limit = selected === 'quality' ? codec.LIMIT : codec.sizeForSeconds(Number(selected), Number(repeat.value));
      const prepared = await reduceImage(source, limit);
      if (revision !== preparationRevision) return;
      clearOutgoing();
      previewFile = prepared.file;
      previewDimensions = prepared.dimensions;
      previewUrl = URL.createObjectURL(previewFile);
      outgoing.src = previewUrl;
      outgoing.hidden = false;
      status.textContent = msg('Verkleinerte Kopie bereit. Das Original bleibt unverändert.',
        'Reduced copy ready. The original is unchanged.');
    } catch {
      if (revision !== preparationRevision) return;
      status.textContent = previewFile
        ? msg('Keine neue Vorschau passt in das Zeitlimit. Die bisherige Kopie bleibt ausgewählt.',
            'No new preview fits the time budget. The previous copy stays selected.')
        : msg('Keine Vorschau passt in das gewählte Zeitlimit. Längeres Ziel wählen.',
            'No preview fits the selected time budget. Choose a longer target.');
    } finally {
      if (revision === preparationRevision) { preparing = false; update(); }
    }
  });
  file.addEventListener('change', () => { clearOutgoing(); update(); });
  repeat.addEventListener('change', update);
  window.addEventListener('pagehide', () => {
    preparationRevision++;
    preparing = false;
    if (active) finish(active, '');
    forgetPartial();
    clearResult();
    clearOutgoing();
    update();
  });
  update();
})();
