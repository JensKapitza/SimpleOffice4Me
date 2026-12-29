/* Quick Share media transport. No request, upload or implicit import. */
(() => {
  'use strict';
  const panel = document.querySelector('[data-acoustic-media]');
  const codec = window.AcousticMediaCodec;
  const storage = window.AcousticMediaStorage;
  const fast = storage ? window.AcousticMediaFastCodec : null;
  const openSink = meta => storage.openSink(meta);
  if (!panel || !codec) return;
  const get = name => panel.querySelector('[data-media-' + name + ']');
  const file = get('file'), band = get('band'), repeat = get('repeat');
  const send = get('send'), receive = get('receive'), stop = get('stop');
  const prepare = get('prepare'), budgetTarget = get('target'), outgoing = get('outgoing');
  const resume = get('resume'), discard = get('discard'), retained = get('retained');
  const budget = get('budget'), status = get('status'), progress = get('progress');
  const save = get('save'), image = get('preview'), audio = get('audio');
  const emptyPreview = image.src, emptyOutgoing = outgoing.src;
  const profileSelect = get('profile'), modeSelect = get('mode');
  const probeSend = get('probe-send'), probeListen = get('probe');
  const envChecks = [...panel.querySelectorAll('[data-media-env]')];
  const hintFast = get('hint-fast'), hintSlow = get('hint-slow');
  const german = document.documentElement.lang !== 'en';
  const msg = (de, en) => german ? de : en;
  let active = null, objectUrl = null, previewFile = null, preparing = false, verified = null;
  let partial = null, partialExpiry = null, previewUrl = null, previewDimensions = '';
  let preparationRevision = 0;
  const contextType = window.AudioContext || window.webkitAudioContext;

  if (!fast && profileSelect) {
    const option = profileSelect.querySelector?.('option[value="fast"]');
    if (option) option.disabled = true;
    if (profileSelect.value === 'fast') profileSelect.value = 'reliable';
  }

  const isFast = () => Boolean(fast) && profileSelect?.value === 'fast';
  const envComplete = () => envChecks.length > 0 && envChecks.every(box => box.checked);
  const fastMode = () => modeSelect?.value === 'qam16' ? 'qam16' : 'qpsk';

  function formatDuration(totalSeconds) {
    const minutes = Math.max(1, Math.round(totalSeconds / 60));
    if (minutes < 60) return msg(`ca. ${minutes} Minuten`, `about ${minutes} minutes`);
    const hours = Math.floor(minutes / 60), rest = minutes % 60;
    return msg(`ca. ${hours} Stunden ${rest} Minuten`, `about ${hours} hours ${rest} minutes`);
  }

  function update() {
    const chosen = previewFile || file.files[0], size = chosen?.size ?? 0;
    const limit = isFast() ? fast.LIMIT_FAST : codec.LIMIT;
    if (hintFast) hintFast.hidden = !isFast();
    if (hintSlow) hintSlow.hidden = isFast();
    const valid = size > 0 && size <= limit;
    const blocked = Boolean(active) || preparing || !valid || (isFast() && !envComplete());
    send.disabled = blocked;
    receive.disabled = Boolean(active) || preparing || (isFast() && !envComplete());
    stop.disabled = !active;
    resume.hidden = discard.hidden = retained.hidden = !partial || Boolean(active) || isFast();
    resume.disabled = discard.disabled = preparing || Boolean(active);
    retained.textContent = partial ? msg(
      `${partial.parts.size} / ${partial.first.count} Blöcke im Speicher. Zum Fortsetzen dieselbe Datei erneut senden.`,
      `${partial.parts.size} / ${partial.first.count} blocks in memory. Resend the same file to resume.`) : '';
    file.disabled = budgetTarget.disabled = Boolean(active) || preparing;
    band.disabled = repeat.disabled = Boolean(active) || preparing || isFast();
    if (profileSelect) profileSelect.disabled = Boolean(active) || preparing;
    if (modeSelect) modeSelect.disabled = Boolean(active) || preparing || !isFast();
    if (probeSend) probeSend.disabled = Boolean(active) || preparing || !isFast();
    if (probeListen) probeListen.disabled = Boolean(active) || preparing || !isFast();
    const source = file.files[0];
    prepare.disabled = Boolean(active) || preparing || isFast() || !source || source.size > 24 * 1024 * 1024
      || !['image/jpeg', 'image/png', 'image/webp'].includes(source.type);
    if (!chosen) { budget.textContent = ''; return; }
    if (!valid) {
      budget.textContent = isFast()
        ? msg('Datei zu groß oder leer. Schnell-Profil bis 100 MiB.', 'File empty or too large. Fast profile up to 100 MiB.')
        : msg('Datei zu groß oder leer. Wähle eine Vorschau bis 16 KiB.', 'File empty or too large. Choose a preview up to 16 KiB.');
      return;
    }
    if (isFast()) {
      const seconds = fast.duration(size, fastMode());
      const kbits = Math.round(size * 8 / seconds / 100) / 10;
      budget.textContent = msg(
        `${size} Byte · Berechnete Signalzeit: ${formatDuration(seconds)} (${kbits} kbit/s netto, rechnerisch, ${fastMode() === 'qam16' ? 'QAM-16' : 'QPSK'})`,
        `${size} bytes · Calculated sound time: ${formatDuration(seconds)} (${kbits} kbit/s net, theoretical, ${fastMode() === 'qam16' ? 'QAM-16' : 'QPSK'})`);
      return;
    }
    const seconds = Math.ceil(codec.duration(size, Number(repeat.value)));
    budget.textContent = (previewFile ? previewDimensions + ' · ' : '') + msg(`${size} Byte · ca. ${seconds} Sekunden Signal`, `${size} bytes · about ${seconds} seconds of sound`);
  }

  function clearResult() {
    for (const element of [save, image, audio]) element.hidden = true;
    save.removeAttribute('download');
    save.removeAttribute('href');
    image.src = emptyPreview; audio.removeAttribute('src');
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = null;
    // Keep an OPFS-backed result alive until its preview/download is released.
    if (verified?.sink) verified.sink.close().catch(() => {
      console.warn('Acoustic media temporary storage could not be removed.');
    });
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
    // A failed teardown step must not leave the remaining resources active.
    const cleanup = action => {
      try { action(); } catch { console.warn('Acoustic media cleanup failed.'); }
    };
    for (const node of [op.processor, op.input, op.silent]) cleanup(() => node?.disconnect());
    for (const source of op.sources) {
      source.onended = null;
      try { source.stop(); } catch { /* Already stopped. */ }
      cleanup(() => source.disconnect());
    }
    op.sources.clear();
    cleanup(() => op.stream?.getTracks().forEach(track => {
      if (op.trackEnded) cleanup(() => track.removeEventListener('ended', op.trackEnded));
      cleanup(() => track.stop());
    }));
    if (op.sink) cleanup(() => op.sink.close().catch(() => {
      console.warn('Acoustic media temporary storage could not be removed.');
    }));
    if (op.ctx && op.ctx.state !== 'closed') cleanup(() => op.ctx.close().catch(() => {}));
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

  function openFastAudioContext(op) {
    // Use one wire clock regardless of the local hardware's default rate.
    // Web Audio converts device input/output to and from this graph rate.
    try { op.ctx = new contextType({sampleRate: 48000}); }
    catch (error) {
      if (error?.name === 'NotSupportedError') throw Error('fast-rate');
      throw error;
    }
    if (op.ctx.sampleRate !== 48000) throw Error('fast-rate');
    return op.ctx;
  }

  function failure(op, error, keepPartial = false) {
    const key = error?.message;
    if (key === 'fast-rate') {
      finish(op, msg('Schnell-Profil benötigt einen 48-kHz-Audiokontext. Verwende ein kompatibles Gerät oder das zuverlässige Profil.',
        'Fast profile requires a 48 kHz audio context. Use a compatible device or the reliable profile.'));
      return;
    }
    if (key === 'storage-memory-limit') {
      finish(op, msg('Kein dauerhafter Browser-Speicher verfügbar. Im RAM sind höchstens 16 MiB möglich. Kleinere Datei oder anderes Empfangsgerät verwenden.',
        'Persistent browser storage unavailable. Memory-only reception is limited to 16 MiB. Use a smaller file or another receiving device.'));
      return;
    }
    if (key === 'storage-backpressure') {
      finish(op, msg('Speicher zu langsam. Bitte die Datei vollständig erneut senden.',
        'Storage too slow. Please send the whole file again.'));
      return;
    }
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

  /* Fast profile: streaming send. The file is hashed once (1 MiB
   * slices, never held in RAM), then sent chunk by chunk from
   * File.slice; only a few encoded frames are buffered ahead. */
  async function hashFile(chosen, op) {
    const sha = new fast.Sha256();
    const step = 1024 * 1024;
    for (let at = 0; at < chosen.size; at += step) {
      if (active !== op) return null;
      const end = Math.min(chosen.size, at + step);
      const bytes = new Uint8Array(await chosen.slice(at, end).arrayBuffer());
      if (active !== op) return null;
      if (bytes.length !== end - at) throw Error('file-read');
      if (at === 0 && !fast.mediaType(bytes.subarray(0, 16))) throw Error('format');
      sha.update(bytes);
    }
    return sha.digest();
  }

  function chunkFileRange(session, index) {
    const start = index === 0 ? 0 : index * fast.CHUNK - fast.META_FAST;
    const len = Math.min(index === 0 ? fast.CHUNK - fast.META_FAST : fast.CHUNK, session.size - start);
    return [start, len];
  }

  /* No resume: every fast transfer starts at block 0 and sends the
   * whole file. A partial fast receive is never offered as a
   * download and cannot be continued from a later block. */
  async function sendFast(op, chosen, mode) {
    status.textContent = msg('Datei wird geprüft (SHA-256) …', 'Checking the file (SHA-256) …');
    op.deadline = setTimeout(() => finish(op, msg(
      'Dateiprüfung hat das Zeitlimit überschritten. Bitte erneut senden.',
      'File verification timed out. Please send again.')), 15 * 60 * 1000);
    const hash = await hashFile(chosen, op);
    if (active !== op) return;
    clearTimeout(op.deadline);
    const session = fast.createSession(hash, chosen.size, mode);
    const profile = fast.profile(op.ctx.sampleRate, mode);
    const encoder = fast.createEncoder(session, profile);
    const queue = [];
    let nextChunk = 0, producing = false, sentBytes = 0, sentChunks = 0;
    const startedAt = Date.now();
    function kickProduce() {
      if (producing || active !== op || nextChunk >= session.count || queue.length >= 8) return;
      producing = true;
      produce().catch(error => { if (active === op) failure(op, error); })
        .finally(() => { producing = false; });
    }
    async function produce() {
      while (active === op && nextChunk < session.count && queue.length < 8) {
        const index = nextChunk++;
        const [start, len] = chunkFileRange(session, index);
        const bytes = new Uint8Array(await chosen.slice(start, start + len).arrayBuffer());
        if (active !== op) return;
        if (bytes.length !== len) throw Error('file-read');
        const payload = fast.chunkPayload(session, index, (at, want) => bytes.subarray(at - start, at - start + want));
        queue.push(encoder.encode(payload));
      }
    }
    function report() {
      const total = chosen.size, done = sentBytes;
      const elapsed = Math.max(1, (Date.now() - startedAt) / 1000);
      const rate = done / elapsed;
      const remain = rate > 0 && done < total ? Math.round((total - done) / rate / 60) : null;
      progress.value = done;
      status.textContent = msg(
        `${done} / ${chosen.size} Byte (${Math.round(done / chosen.size * 100)} %) · ${Math.round(elapsed / 60)} Min. · Rest ${remain === null ? '–' : `ca. ${remain} Min.`}`,
        `${done} / ${chosen.size} bytes (${Math.round(done / chosen.size * 100)}%) · ${Math.round(elapsed / 60)} min elapsed · remaining ${remain === null ? '–' : `about ${remain} min`}`);
    }
    progress.hidden = false;
    progress.max = chosen.size;
    progress.value = 0;
    status.textContent = msg('Datei wird per Ton gesendet …', 'Sending the file by sound …');
    kickProduce();
    let nextAt = null, cursor = 0;
    function interrupted() {
      finish(op, msg('Audio wurde unterbrochen. Bitte App geöffnet lassen und erneut senden.',
        'Audio was interrupted. Leave the app open and send again.'));
    }
    function schedule() {
      if (active !== op || cursor >= session.count) return;
      if (nextAt === null) {
        // Prebuffer before anchoring the first frame to the live audio clock.
        if (queue.length < Math.min(3, session.count)) { kickProduce(); return; }
        nextAt = op.ctx.currentTime + .12;
      }
      if (op.ctx.currentTime > nextAt) { interrupted(); return; }
      while (queue.length > 0 && nextAt < op.ctx.currentTime + 1.5) {
        const samples = queue.shift();
        const buffer = op.ctx.createBuffer(1, samples.length, profile.rate);
        buffer.getChannelData(0).set(samples);
        const source = op.ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(op.ctx.destination);
        const last = ++cursor === session.count;
        const frameBytes = chunkFileRange(session, cursor - 1)[1];
        op.sources.add(source);
        source.onended = () => {
          source.disconnect(); op.sources.delete(source);
          if (active !== op) return;
          sentBytes += frameBytes; sentChunks++;
          report();
          if (last) {
            const minutes = Math.round((Date.now() - startedAt) / 60000);
            finish(op, msg(`Signal gesendet (${sentChunks} Blöcke, ${minutes} Min.). Beim Empfänger auf „Datei geprüft“ warten.`,
              `Sound sent (${sentChunks} blocks, ${minutes} min). Wait for the receiver to confirm the file was verified.`));
          }
        };
        if (op.ctx.currentTime > nextAt) { interrupted(); return; }
        source.start(nextAt);
        nextAt += samples.length / profile.rate;
      }
      kickProduce();
    }
    // Later timer callbacks run outside the send handler's try/catch.
    function scheduleSafely() {
      try { schedule(); } catch (error) { failure(op, error); }
    }
    op.clock = setInterval(scheduleSafely, 150);
    const totalSeconds = fast.duration(chosen.size, mode, profile.rate) + 600;
    op.deadline = setTimeout(() => failure(op), Math.ceil(totalSeconds * 1000));
    scheduleSafely();
  }

  send.addEventListener('click', async () => {
    if (active || preparing || !supported()) return;
    if (isFast()) {
      const chosen = previewFile || file.files[0], mode = fastMode();
      if (!chosen || chosen.size < 1 || chosen.size > fast.LIMIT_FAST || !envComplete()) return;
      const op = begin();
      try {
        openFastAudioContext(op);
        await op.ctx.resume();
        if (active !== op) return;
        await sendFast(op, chosen, mode);
      } catch (error) { failure(op, error); }
      return;
    }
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

  function showFastResult(blob, mime, name, retainedSink, hash) {
    objectUrl = URL.createObjectURL(blob);
    verified = {mime, name, blob, sink: retainedSink, hash: hash?.slice()};
    const preview = mime.startsWith('image/') ? image : audio;
    preview.src = objectUrl;
    preview.hidden = false;
    save.href = objectUrl;
    save.download = name;
    save.hidden = false;
  }

  function showResult(result) {
    objectUrl = URL.createObjectURL(new Blob([result.bytes], {type: result.mime}));
    verified = result;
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

  /* Fast profile: persistent sink (OPFS, then IndexedDB, then memory)
   * with a 16 MiB cap for the memory-only fallback. Only verified file
   * bytes are published. There is no resume: an interrupted fast transfer
   * restarts from block 0, and a partial file is never offered. */
  function listenFast(op, profile) {
    let meta = null, sink = null, received = new Set(), writeChain = Promise.resolve();
    let startedAt = Date.now(), receivedBytes = 0, media = null;
    const expectedMode = profile.mode === 'qam16' ? 1 : 0;
    // The microphone cannot pause for storage I/O. Bound outstanding frames
    // (including the current write); never silently drop a file block.
    const maxPendingFrames = 64;
    let pendingFrames = 0;
    const queuedSeqs = new Set();
    const decoder = new fast.Decoder(profile, frame => {
      if (active !== op || op.finishing) return;
      // Bind the session before queuing any I/O, including opening storage.
      // A late join without block zero cannot resume a fast transfer.
      if (!meta) {
        if (frame.seq !== 0 || frame.mode !== expectedMode) return;
        let candidate;
        try { candidate = fast.parseMeta(frame.payload); } catch { return; }
        if (candidate.mode !== profile.mode || !fast.matchesSession(frame, candidate)) return;
        const prefix = frame.payload.subarray(fast.META_FAST, fast.META_FAST + Math.min(candidate.size, 16));
        media = fast.mediaType(prefix);
        if (!media) { failure(op, Error('format')); return; }
        meta = candidate;
        // A valid first frame ends signal acquisition, even while storage opens.
        clearTimeout(op.deadline);
        op.deadline = setTimeout(() => finish(op, msg(
          'Empfangsspeicher konnte nicht rechtzeitig geöffnet werden. Bitte erneut senden.',
          'Opening receive storage timed out. Please send again.')), 45_000);
        status.textContent = msg('Empfangsspeicher wird vorbereitet …', 'Preparing receive storage …');
      }
      if (!fast.matchesSession(frame, meta) || received.has(frame.seq) || queuedSeqs.has(frame.seq)) return;
      if (pendingFrames >= maxPendingFrames) {
        failure(op, Error('storage-backpressure'));
        return;
      }
      pendingFrames++;
      queuedSeqs.add(frame.seq);
      writeChain = writeChain.then(() => onFastFrame(frame)).catch(error => failure(op, error))
        .finally(() => {
          pendingFrames--;
          queuedSeqs.delete(frame.seq);
        });
    });
    async function onFastFrame(frame) {
      if (active !== op || op.finishing || frame.mode !== expectedMode) return;
      if (!sink) {
        const opened = await openSink(meta);
        if (active !== op) { await opened.close(); return; }
        sink = opened;
        op.sink = sink;
        clearTimeout(op.deadline);
        const seconds = fast.duration(meta.size, meta.mode, profile.rate) + 900;
        op.deadline = setTimeout(() => finish(op,
          msg('Datei unvollständig. Bitte vollständig von vorne erneut senden.', 'File incomplete. Please send the whole file again from the start.')), seconds * 1000);
        progress.hidden = false;
        progress.max = meta.size;
        status.textContent = msg('Datei wird empfangen …', 'Receiving the file …');
      }
      if (!meta || !sink || !fast.matchesSession(frame, meta)) return;
      if (received.has(frame.seq)) return;
      const fileOffset = frame.seq === 0 ? 0 : frame.seq * fast.CHUNK - fast.META_FAST;
      const bytes = frame.seq === 0 ? frame.payload.subarray(fast.META_FAST) : frame.payload;
      const len = Math.min(bytes.length, meta.size - fileOffset);
      await sink.write(frame.seq, bytes.subarray(0, len), fileOffset);
      if (active !== op) return;
      received.add(frame.seq);
      receivedBytes += len;
      const elapsed = Math.max(1, (Date.now() - startedAt) / 1000);
      const rate = receivedBytes / elapsed;
      const remain = rate > 0 && receivedBytes < meta.size ? Math.round((meta.size - receivedBytes) / rate / 60) : null;
      progress.value = receivedBytes;
      status.textContent = msg(
        `${receivedBytes} / ${meta.size} Byte (${Math.round(receivedBytes / meta.size * 100)} %) · Rest ${remain === null ? '–' : `ca. ${remain} Min.`}`,
        `${receivedBytes} / ${meta.size} bytes (${Math.round(receivedBytes / meta.size * 100)}%) · remaining ${remain === null ? '–' : `about ${remain} min`}`);
      if (received.size === meta.count) {
        op.finishing = true;
        clearTimeout(op.deadline);
        op.deadline = setTimeout(() => finish(op, msg(
          'Dateiprüfung hat das Zeitlimit überschritten. Bitte erneut senden.',
          'File verification timed out. Please send again.')), 15 * 60 * 1000);
        status.textContent = msg('Datei wird geprüft (SHA-256) …', 'Checking the file (SHA-256) …');
        // All frames are stored. Release the microphone before disk verification.
        op.processor.onaudioprocess = null;
        const tracks = op.stream?.getTracks?.() ?? [];
        for (const track of tracks) {
          if (op.trackEnded) track.removeEventListener('ended', op.trackEnded);
        }
        for (const track of tracks) track.stop();
        op.stream = null;
        const ok = await sink.verify(meta.hash);
        if (active !== op) return;
        if (!ok) { failure(op, Error('digest')); return; }
        const [mime, name] = media;
        const blob = await sink.toBlob(mime);
        if (active !== op) return;
        const retainedSink = sink.kind === 'opfs' ? sink : null;
        showFastResult(blob, mime, name, retainedSink, meta.hash);
        if (retainedSink) op.sink = null;
        finish(op, msg('Datei geprüft. Du kannst sie speichern.', 'File verified. You can save it.'));
      }
    }
    op.input = op.ctx.createMediaStreamSource(op.stream);
    op.processor = op.ctx.createScriptProcessor(2048, 1, 1);
    op.silent = op.ctx.createGain();
    op.silent.gain.value = 0;
    op.processor.onaudioprocess = event => {
      if (active !== op || op.finishing) return;
      try { decoder.push(event.inputBuffer.getChannelData(0)); }
      catch (error) { failure(op, error); }
    };
    op.input.connect(op.processor);
    op.processor.connect(op.silent);
    op.silent.connect(op.ctx.destination);
    op.deadline = setTimeout(() => finish(op,
      msg('Kein Signal erkannt. Auf beiden Geräten Schnell-Profil und denselben Modus wählen.',
        'No signal detected. Choose the fast profile and the same mode on both devices.')), 45_000);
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
      resumed.catch(error => { if (active === op) failure(op, error, true); });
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

  receive.addEventListener('click', async () => {
    if (active || preparing || !supported()) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      status.textContent = msg('Mikrofon nicht verfügbar.', 'Microphone unavailable.');
      return;
    }
    if (!isFast()) { startReceiving(false); return; }
    clearResult();
    const op = begin();
    status.textContent = msg('Mikrofonzugriff wird angefordert …', 'Requesting microphone access …');
    try {
      openFastAudioContext(op);
      // Permission prompts and AudioContext.resume() may remain pending indefinitely.
      op.deadline = setTimeout(() => finish(op, msg(
        'Mikrofon konnte nicht rechtzeitig gestartet werden. Bitte erneut versuchen.',
        'Microphone startup timed out. Please try again.')), 60_000);
      const resumed = op.ctx.resume();
      resumed.catch(error => { if (active === op) failure(op, error); });
      op.stream = await navigator.mediaDevices.getUserMedia({
        audio: {channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: false}, video: false,
      });
      if (active !== op) { op.stream.getTracks().forEach(track => track.stop()); return; }
      const tracks = op.stream.getTracks();
      op.trackEnded = () => finish(op,
        msg('Mikrofonverbindung unterbrochen. Starte den Empfang erneut.', 'Microphone disconnected. Start receiving again.'));
      for (const track of tracks) track.addEventListener('ended', op.trackEnded, {once: true});
      if (!tracks.length || tracks.some(track => track.readyState === 'ended')) { op.trackEnded(); return; }
      await resumed;
      if (active === op) {
        clearTimeout(op.deadline);
        listenFast(op, fast.profile(op.ctx.sampleRate, fastMode()));
      }
    } catch (error) { failure(op, error); }
  });

  resume.addEventListener('click', () => startReceiving(true));
  discard.addEventListener('click', () => {
    forgetPartial();
    status.textContent = msg('Teilblöcke verworfen.', 'Partial blocks discarded.');
    update();
  });


  async function playProbe(op) {
    const ctx = openFastAudioContext(op);
    op.deadline = setTimeout(() => finish(op, msg('Prüfsignal konnte nicht gesendet werden.',
      'Could not send the probe signal.')), 10000);
    await ctx.resume();
    if (active !== op) return;
    const profile = fast.profile(ctx.sampleRate, 'qpsk');
    const samples = fast.probeSamples(profile, 2);
    const buffer = ctx.createBuffer(1, samples.length, profile.rate);
    buffer.getChannelData(0).set(samples);
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    op.sources.add(source);
    source.connect(ctx.destination);
    source.onended = () => finish(op, msg('Prüfsignal gesendet.', 'Probe signal sent.'));
    source.start();
  }

  function findProbeLag(recording, template) {
    let best = -1, bestScore = 0.5;
    // OFDM symbol boundaries can fall at any sample, not only multiples of eight.
    // SNR measurement requires at least four complete symbols after the lock.
    for (let lag = 0; lag + 4 * template.length <= recording.length; lag++) {
      let num = 0, e1 = 0, e2 = 0;
      for (let i = 0; i < template.length; i++) {
        const x = recording[lag + i], y = template[i];
        num += x * y; e1 += x * x; e2 += y * y;
      }
      const score = num / Math.sqrt(e1 * e2 + 1e-12);
      if (score > bestScore) { bestScore = score; best = lag; }
    }
    return best;
  }

  if (probeSend) probeSend.addEventListener('click', async () => {
    if (!fast || probeSend.disabled || active || preparing || !isFast() || !supported()) return;
    const op = begin();
    status.textContent = msg('Prüfsignal wird gesendet …', 'Sending the probe signal …');
    try { await playProbe(op); }
    catch (error) {
      if (error?.message === 'fast-rate') failure(op, error);
      else finish(op, msg('Prüfsignal konnte nicht gesendet werden.', 'Could not send the probe signal.'));
    }
  });

  if (probeListen) probeListen.addEventListener('click', async () => {
    if (active || preparing || !supported() || !fast) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      status.textContent = msg('Mikrofon nicht verfügbar.', 'Microphone unavailable.');
      return;
    }
    const op = begin();
    status.textContent = msg('Mikrofonzugriff wird angefordert …', 'Requesting microphone access …');
    try {
      openFastAudioContext(op);
      op.deadline = setTimeout(() => finish(op, msg(
        'Mikrofon konnte nicht rechtzeitig gestartet werden. Bitte erneut versuchen.',
        'Microphone startup timed out. Please try again.')), 60_000);
      const resumed = op.ctx.resume();
      resumed.catch(error => { if (active === op) failure(op, error); });
      op.stream = await navigator.mediaDevices.getUserMedia({
        audio: {channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: false}, video: false,
      });
      if (active !== op) { op.stream.getTracks().forEach(track => track.stop()); return; }
      const tracks = op.stream.getTracks();
      op.trackEnded = () => finish(op,
        msg('Mikrofonverbindung unterbrochen. Starte den Empfang erneut.', 'Microphone disconnected. Start receiving again.'));
      for (const track of tracks) track.addEventListener('ended', op.trackEnded, {once: true});
      if (!tracks.length || tracks.some(track => track.readyState === 'ended')) { op.trackEnded(); return; }
      await resumed;
      if (active !== op) return;
      clearTimeout(op.deadline);
      const profile = fast.profile(op.ctx.sampleRate, 'qpsk');
      const template = fast.probeSamples(profile, 2).subarray(0, profile.symbol);
      // Bound the recording by samples as well as wall time: timers may be delayed.
      const capture = new Float32Array(profile.rate * 6);
      let captured = 0;
      op.input = op.ctx.createMediaStreamSource(op.stream);
      op.processor = op.ctx.createScriptProcessor(2048, 1, 1);
      op.silent = op.ctx.createGain();
      op.silent.gain.value = 0;
      op.processor.onaudioprocess = event => {
        if (active !== op) return;
        try {
          const samples = event.inputBuffer.getChannelData(0);
          const length = Math.min(samples.length, capture.length - captured);
          capture.set(samples.subarray(0, length), captured);
          captured += length;
          if (captured === capture.length) measureProbe();
        } catch { invalidProbe(); }
      };
      op.input.connect(op.processor);
      op.processor.connect(op.silent);
      op.silent.connect(op.ctx.destination);
      status.textContent = msg('Hört auf das Prüfsignal (bis zu 6 Sekunden) …', 'Listening for the probe signal (up to 6 seconds) …');
      function invalidProbe() {
        if (active !== op) return;
        if (modeSelect) modeSelect.value = 'qpsk';
        finish(op, msg('Prüfsignal ungültig oder zu kurz. QPSK empfohlen (sicherer Modus).', 'Probe signal invalid or too short. QPSK recommended (safer mode).'));
      }
      function measureProbe() {
        if (active !== op) return;
        try {
          const recording = capture.subarray(0, captured);
          const lag = findProbeLag(recording, template);
          if (lag < 0) {
            if (modeSelect) modeSelect.value = 'qpsk';
            finish(op, msg('Kein Prüfsignal gehört. QPSK empfohlen (sicherer Modus).', 'No probe signal heard. QPSK recommended (safer mode).'));
            return;
          }
          const aligned = recording.subarray(lag, Math.min(recording.length, lag + 16 * profile.symbol));
          const measured = fast.measureSnr(aligned, profile);
          if (modeSelect) modeSelect.value = measured.recommended;
          finish(op, msg(`Gemessen: ${measured.snrDb.toFixed(1)} dB SNR · ${measured.recommended === 'qam16' ? 'QAM-16' : 'QPSK'} empfohlen.`,
            `Measured: ${measured.snrDb.toFixed(1)} dB SNR · ${measured.recommended === 'qam16' ? 'QAM-16' : 'QPSK'} recommended.`));
        } catch { invalidProbe(); }
      }
      op.deadline = setTimeout(measureProbe, 6000);
    } catch (error) { failure(op, error); }
  });

  let nativeSavePending = false;
  save.addEventListener('click', async event => {
    const native = window.SimpleOfficeAcousticMedia, result = verified;
    if (!result || typeof native?.save !== 'function') return;
    event.preventDefault();
    if (nativeSavePending) return;
    const size = result.bytes?.length ?? result.blob?.size;
    const large = size > 16 * 1024;
    const streaming = ['beginStream', 'appendStream', 'finishStream', 'cancelStream']
      .every(key => typeof native[key] === 'function');
    if (!size || (large && (!streaming || !result.blob || result.hash?.length !== 32 || size > 100 * 1024 * 1024))) {
      status.textContent = msg('Android-Dateidialog: maximal 16 KiB ohne Streaming. Für größere Dateien einen normalen Browser verwenden.',
        'Android file picker: up to 16 KiB without streaming. Use a regular browser for larger files.');
      return;
    }
    nativeSavePending = true;
    let id = '';
    try {
      if (large) {
        const hash = [...result.hash].map(byte => byte.toString(16).padStart(2, '0')).join('');
        status.textContent = msg('Datei wird für den Android-Dateidialog vorbereitet …', 'Preparing file for Android Files …');
        id = native.beginStream(result.mime, size, hash);
        if (!id) throw Error('native-stream');
        for (let offset = 0; offset < size; offset += 16 * 1024) {
          const end = Math.min(offset + 16 * 1024, size);
          const bytes = new Uint8Array(await result.blob.slice(offset, end).arrayBuffer());
          if (verified !== result) return;
          if (bytes.length !== end - offset ||
              !native.appendStream(id, offset, btoa(String.fromCharCode(...bytes)))) throw Error('native-stream');
        }
        if (!native.finishStream(id)) throw Error('native-stream');
        id = '';
        status.textContent = msg('Speicherziel im Android-Dateidialog auswählen.', 'Choose the destination in Android Files.');
        return;
      }
      const bytes = result.bytes ?? new Uint8Array(await result.blob.arrayBuffer());
      if (verified !== result) return;
      if (bytes.length !== size) throw Error('size');
      native.save(result.mime, btoa(String.fromCharCode(...bytes)));
    } catch {
      if (verified === result) status.textContent = msg('Android-Dateiverwaltung konnte nicht geöffnet werden.',
        'Android Files could not be opened.');
    } finally {
      try { if (id) native.cancelStream(id); } finally { nativeSavePending = false; }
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

  function cancelPreparation() {
    preparationRevision++;
    preparing = false;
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
      if (revision !== preparationRevision || file.files[0] !== source || isFast()) return;
      // Allocate the new preview URL before replacing the current selection.
      let nextUrl;
      try { nextUrl = URL.createObjectURL(prepared.file); }
      catch {
        status.textContent = previewFile
          ? msg('Vorschau konnte nicht geöffnet werden. Die bisherige Kopie bleibt ausgewählt.',
              'Could not open the preview. The previous copy stays selected.')
          : msg('Vorschau konnte nicht geöffnet werden. Das Original bleibt ausgewählt.',
              'Could not open the preview. The original stays selected.');
        return;
      }
      clearOutgoing();
      previewFile = prepared.file;
      previewDimensions = prepared.dimensions;
      previewUrl = nextUrl;
      outgoing.src = previewUrl;
      outgoing.hidden = false;
      status.textContent = msg('Verkleinerte Kopie bereit. Das Original bleibt unverändert.',
        'Reduced copy ready. The original is unchanged.');
    } catch {
      if (revision !== preparationRevision || file.files[0] !== source || isFast()) return;
      status.textContent = previewFile
        ? msg('Keine neue Vorschau passt in das Zeitlimit. Die bisherige Kopie bleibt ausgewählt.',
            'No new preview fits the time budget. The previous copy stays selected.')
        : msg('Keine Vorschau passt in das gewählte Zeitlimit. Längeres Ziel wählen.',
            'No preview fits the selected time budget. Choose a longer target.');
    } finally {
      if (revision === preparationRevision) { preparing = false; update(); }
    }
  });
  file.addEventListener('change', () => { cancelPreparation(); clearOutgoing(); update(); });
  repeat.addEventListener('change', update);
  profileSelect?.addEventListener('change', () => {
    cancelPreparation();
    const hadPreview = Boolean(previewFile);
    clearOutgoing();
    if (hadPreview) status.textContent = msg('Vorbereitete Kopie verworfen. Original ausgewählt.',
      'Prepared copy discarded. Original selected.');
    update();
  });
  modeSelect?.addEventListener('change', update);
  for (const box of envChecks) box.addEventListener('change', update);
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
