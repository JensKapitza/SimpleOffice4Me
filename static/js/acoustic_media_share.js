/* Quick Share media transport. No request, upload or implicit import. */
(() => {
  'use strict';
  const panel = document.querySelector('[data-acoustic-media]');
  const codec = window.AcousticMediaCodec;
  const fast = window.AcousticMediaFastCodec;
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
        ? msg('Datei zu groß oder leer. Schnell-Profil bis 100 MB.', 'File empty or too large. Fast profile up to 100 MB.')
        : msg('Datei zu groß oder leer. Wähle eine Vorschau bis 16 KiB.', 'File empty or too large. Choose a preview up to 16 KiB.');
      return;
    }
    if (isFast()) {
      const seconds = fast.duration(size, fastMode());
      const kbits = Math.round(size * 8 / seconds / 100) / 10;
      budget.textContent = msg(
        `${size} Byte · ${formatDuration(seconds)} Signal (${kbits} kbit/s netto, ${fastMode() === 'qam16' ? 'QAM-16' : 'QPSK'})`,
        `${size} bytes · ${formatDuration(seconds)} of sound (${kbits} kbit/s net, ${fastMode() === 'qam16' ? 'QAM-16' : 'QPSK'})`);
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
    if (op.sink) op.sink.close().catch(() => {
      console.warn('Acoustic media temporary storage could not be removed.');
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
    const hash = await hashFile(chosen, op);
    if (active !== op) return;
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

  function showFastResult(blob, mime, name, retainedSink) {
    objectUrl = URL.createObjectURL(blob);
    verified = {mime, name, blob, sink: retainedSink};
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
   * so a 100 MB file never sits in RAM. Only verified file bytes are
   * stored. There is no resume: an interrupted fast transfer
   * restarts from block 0, and a partial file is never offered. */
  const hexId = id => [...id].map(b => b.toString(16).padStart(2, '0')).join('');

  // Only v2 entries are protected by this origin-scoped lease. Never sweep
  // legacy entries: another tab running older code may still own one.
  async function acquireStorageLease(key, sweep) {
    const locks = navigator.locks;
    if (!locks?.request) return null;
    try {
      await locks.request(key, {ifAvailable: true}, async lock => {
        if (lock) await sweep();
      });
    } catch { /* Recovery is best effort; a failed sweep must not prevent reception. */ }
    let unlock, request;
    const hold = new Promise(resolve => { unlock = resolve; });
    try {
      const acquired = await new Promise((resolve, reject) => {
        request = locks.request(key, {mode: 'shared', ifAvailable: true}, lock => {
          resolve(Boolean(lock));
          if (lock) return hold;
        });
        request.catch(reject);
      });
      if (!acquired) return null;
    } catch { return null; }
    return async () => { unlock(); await request; };
  }

  async function acquireOpfsLease(dir) {
    if (!dir.entries) return null;
    return acquireStorageLease('acoustic-fast-opfs-v2', async () => {
      for await (const [name, entry] of dir.entries()) {
        if (entry.kind !== 'file' || !/^acoustic-fast-v2-[0-9a-f]{16}-[0-9a-f]{32}\.bin$/.test(name)) continue;
        try { await dir.removeEntry(name); }
        catch { console.warn('Acoustic media temporary storage could not be removed.'); }
      }
    });
  }

  async function openSink(meta) {
    const name = 'acoustic-fast-' + hexId(meta.id);
    let releaseOpfs = null;
    try {
      if (navigator.storage?.getDirectory) {
        const dir = await navigator.storage.getDirectory();
        releaseOpfs = await acquireOpfsLease(dir);
        const prefix = releaseOpfs ? 'acoustic-fast-v2-' + hexId(meta.id) : name;
        const filename = prefix + '-' + hexId(crypto.getRandomValues(new Uint8Array(16))) + '.bin';
        const handle = await dir.getFileHandle(filename, {create: true});
        let writable;
        try { writable = await handle.createWritable(); }
        catch (error) { await dir.removeEntry(filename); throw error; }
        let tail = Promise.resolve(), closing = null, committed = false, verifiedFile = null;
        const enqueue = action => {
          if (closing) return Promise.reject(Error('storage-closed'));
          const pending = tail.then(action);
          tail = pending.catch(() => {});
          return pending;
        };
        return {
          kind: 'opfs',
          write(_index, bytes, offset) {
            const snapshot = bytes.slice();
            return enqueue(async () => {
              if (committed) throw Error('storage-closed');
              await writable.write({type: 'write', position: offset, data: snapshot});
            });
          },
          verify(hash) {
            return enqueue(async () => {
              if (committed) throw Error('storage-closed');
              await writable.close();
              committed = true;
              const file = await handle.getFile(), sha = new fast.Sha256(), step = 1024 * 1024;
              if (file.size !== meta.size) return false;
              for (let at = 0; at < file.size; at += step) {
                sha.update(new Uint8Array(await file.slice(at, Math.min(file.size, at + step)).arrayBuffer()));
              }
              if (!sha.digest().every((b, i) => b === hash[i])) return false;
              verifiedFile = file;
              return true;
            });
          },
          toBlob(mime) {
            return enqueue(() => {
              if (!verifiedFile) throw Error('digest');
              return new Blob([verifiedFile], {type: mime});
            });
          },
          close() {
            if (!closing) closing = tail.then(async () => {
              try { if (!committed) await writable.abort(); }
              finally {
                verifiedFile = null;
                try { await dir.removeEntry(filename); }
                finally { await releaseOpfs?.(); }
              }
            });
            return closing;
          },
        };
      }
    } catch { /* Fall through to IndexedDB. */
      await releaseOpfs?.();
    }
    let db = null, releaseIdb = null;
    try {
      if (window.indexedDB) {
        // A transfer ID comes from the sender; use a local random namespace
        // so concurrent receptions cannot overwrite or delete each other's chunks.
        const randomId = hexId(crypto.getRandomValues(new Uint8Array(16)));
        db = await new Promise((resolve, reject) => {
          const req = indexedDB.open('acoustic-media-fast', 1);
          let abandoned = false;
          req.onblocked = () => { abandoned = true; reject(Error('storage-blocked')); };
          req.onupgradeneeded = () => {
            if (abandoned) req.transaction.abort();
            else req.result.createObjectStore('chunks');
          };
          req.onsuccess = () => {
            if (abandoned) req.result.close();
            else resolve(req.result);
          };
          req.onerror = () => reject(req.error);
        });
        let closing = null, verifiedBlob = null, revision = 0;
        const transact = (mode, action) => new Promise((resolve, reject) => {
          const tx = db.transaction('chunks', mode);
          const req = action(tx.objectStore('chunks'));
          // Request success is not a committed transaction.
          tx.oncomplete = () => resolve(req.result);
          tx.onabort = () => reject(tx.error || Error('storage-transaction'));
        });
        // Only this reserved namespace is swept; legacy clients never write it.
        const managed = 'acoustic-fast-idb-v2:';
        releaseIdb = await acquireStorageLease('acoustic-fast-idb-v2', () =>
          transact('readwrite', store => store.delete(IDBKeyRange.bound(managed, managed + '\uffff'))));
        const prefix = (releaseIdb ? managed + hexId(meta.id) : name) + ':' + randomId + ':';
        const get = index => closing ? Promise.reject(Error('storage-closed'))
          : transact('readonly', store => store.get(prefix + index));
        return {
          kind: 'idb',
          async write(index, bytes) {
            if (closing) throw Error('storage-closed');
            verifiedBlob = null;
            revision++;
            await transact('readwrite', store => store.put(bytes.slice(), prefix + index));
          },
          async verify(hash) {
            verifiedBlob = null;
            const checkedRevision = ++revision;
            const sha = new fast.Sha256(), parts = [];
            let total = 0;
            for (let i = 0; i < meta.count; i++) {
              const bytes = await get(i);
              const expected = Math.min(fast.CHUNK - (i === 0 ? fast.META_FAST : 0), meta.size - total);
              if (!(bytes instanceof Uint8Array) || expected <= 0 || bytes.length !== expected) return false;
              sha.update(bytes);
              parts.push(bytes);
              total += bytes.length;
            }
            if (closing || checkedRevision !== revision || total !== meta.size || !sha.digest().every((b, i) => b === hash[i])) return false;
            // Publish the exact checked snapshot, not a second read of mutable storage.
            verifiedBlob = new Blob(parts);
            return true;
          },
          async toBlob(mime) {
            if (closing) throw Error('storage-closed');
            if (!verifiedBlob) throw Error('digest');
            return new Blob([verifiedBlob], {type: mime});
          },
          async close() {
            // The delete transaction follows all earlier writes on this store.
            // No later operation may use this sink once closing begins.
            if (!closing) closing = transact('readwrite', store =>
              store.delete(IDBKeyRange.bound(prefix, prefix + '\uffff'))).finally(async () => {
                verifiedBlob = null;
                try { db.close(); }
                finally { await releaseIdb?.(); }
              });
            return closing;
          },
        };
      }
    } catch { /* Fall through to memory. */
      try { db?.close(); }
      finally { await releaseIdb?.(); }
    }
    const parts = new Map();
    let closed = false, verified = false;
    const requireOpen = () => { if (closed) throw Error('storage-closed'); };
    return {
      kind: 'memory',
      async write(index, bytes) {
        requireOpen();
        verified = false;
        parts.set(index, bytes.slice());
      },
      async verify(hash) {
        requireOpen();
        verified = false;
        if (parts.size !== meta.count) return false;
        const sha = new fast.Sha256();
        let total = 0;
        for (let i = 0; i < meta.count; i++) {
          const bytes = parts.get(i);
          const expected = Math.min(fast.CHUNK - (i === 0 ? fast.META_FAST : 0), meta.size - total);
          if (!(bytes instanceof Uint8Array) || expected <= 0 || bytes.length !== expected) return false;
          sha.update(bytes);
          total += bytes.length;
        }
        verified = total === meta.size && sha.digest().every((b, i) => b === hash[i]);
        return verified;
      },
      async toBlob(mime) {
        requireOpen();
        if (!verified) throw Error('digest');
        return new Blob([...parts.keys()].sort((a, b) => a - b).map(i => parts.get(i)), {type: mime});
      },
      async close() { closed = true; verified = false; parts.clear(); },
    };
  }

  function listenFast(op, profile) {
    let meta = null, sink = null, received = new Set(), writeChain = Promise.resolve();
    let startedAt = Date.now(), receivedBytes = 0, firstBytes = null;
    const expectedMode = profile.mode === 'qam16' ? 1 : 0;
    // The microphone cannot pause for storage I/O. Bound outstanding frames
    // (including the current write); never silently drop a file block.
    const maxPendingFrames = 64;
    let pendingFrames = 0, writingSeq = null;
    const queuedSeqs = new Set();
    const decoder = new fast.Decoder(profile, frame => {
      if (active !== op || op.finishing) return;
      // Only a validated session can identify duplicates safely. Before
      // metadata is accepted, keep the original bounded admission path.
      const tracked = meta !== null;
      if (tracked && (!fast.matchesSession(frame, meta) || received.has(frame.seq) ||
          writingSeq === frame.seq || queuedSeqs.has(frame.seq))) return;
      if (pendingFrames >= maxPendingFrames) {
        failure(op, Error('storage-backpressure'));
        return;
      }
      pendingFrames++;
      if (tracked) queuedSeqs.add(frame.seq);
      writeChain = writeChain.then(() => onFastFrame(frame)).catch(error => failure(op, error))
        .finally(() => {
          pendingFrames--;
          if (tracked) queuedSeqs.delete(frame.seq);
        });
    });
    async function onFastFrame(frame) {
      if (active !== op || op.finishing || frame.mode !== expectedMode) return;
      if (frame.seq === 0 && !meta) {
        let candidate;
        try { candidate = fast.parseMeta(frame.payload); } catch { return; }
        if (candidate.mode !== profile.mode || !fast.matchesSession(frame, candidate)) return;
        const opened = await openSink(candidate);
        if (active !== op) { await opened.close(); return; }
        meta = candidate;
        sink = opened;
        op.sink = sink;
        firstBytes = frame.payload.slice(fast.META_FAST, fast.META_FAST + 16);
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
      writingSeq = frame.seq;
      try { await sink.write(frame.seq, bytes.subarray(0, len), fileOffset); }
      finally { writingSeq = null; }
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
        const ok = await sink.verify(meta.hash);
        if (active !== op) return;
        if (!ok) { failure(op, Error('digest')); return; }
        const type = fast.mediaType(firstBytes || new Uint8Array(0));
        const mime = type?.[0] || 'application/octet-stream';
        const name = type?.[1] || 'acoustic-file';
        const blob = await sink.toBlob(mime);
        if (active !== op) return;
        const retainedSink = sink.kind === 'opfs' ? sink : null;
        showFastResult(blob, mime, name, retainedSink);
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
      const resumed = op.ctx.resume();
      resumed.catch(() => {});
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
      if (active === op) listenFast(op, fast.profile(op.ctx.sampleRate, fastMode()));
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
      const resumed = op.ctx.resume();
      resumed.catch(() => {});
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
        const samples = event.inputBuffer.getChannelData(0);
        const length = Math.min(samples.length, capture.length - captured);
        capture.set(samples.subarray(0, length), captured);
        captured += length;
        if (captured === capture.length) measureProbe();
      };
      op.input.connect(op.processor);
      op.processor.connect(op.silent);
      op.silent.connect(op.ctx.destination);
      status.textContent = msg('Hört auf das Prüfsignal (bis zu 6 Sekunden) …', 'Listening for the probe signal (up to 6 seconds) …');
      function measureProbe() {
        if (active !== op) return;
        const recording = capture.subarray(0, captured);
        const lag = findProbeLag(recording, template);
        if (lag < 0) {
          finish(op, msg('Kein Prüfsignal gehört. QPSK empfohlen (sicherer Modus).', 'No probe signal heard. QPSK recommended (safer mode).'));
          if (modeSelect) modeSelect.value = 'qpsk';
          update();
          return;
        }
        try {
          const aligned = recording.subarray(lag, Math.min(recording.length, lag + 16 * profile.symbol));
          const measured = fast.measureSnr(aligned, profile);
          if (modeSelect) modeSelect.value = measured.recommended;
          finish(op, msg(`Gemessen: ${measured.snrDb.toFixed(1)} dB SNR · ${measured.recommended === 'qam16' ? 'QAM-16' : 'QPSK'} empfohlen.`,
            `Measured: ${measured.snrDb.toFixed(1)} dB SNR · ${measured.recommended === 'qam16' ? 'QAM-16' : 'QPSK'} recommended.`));
        } catch {
          finish(op, msg('Prüfsignal ungültig oder zu kurz. QPSK empfohlen (sicherer Modus).', 'Probe signal invalid or too short. QPSK recommended (safer mode).'));
          if (modeSelect) modeSelect.value = 'qpsk';
        }
        update();
      }
      op.deadline = setTimeout(measureProbe, 6000);
    } catch (error) { failure(op, error); }
  });

  save.addEventListener('click', event => {
    const native = window.SimpleOfficeAcousticMedia;
    if (!verified?.bytes || typeof native?.save !== 'function') return;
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
