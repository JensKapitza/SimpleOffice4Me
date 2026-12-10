/* Offline SimpleOffice PhasePack decoder. No network, imports, or automatic execution. */
(() => {
  'use strict';
  const LIMIT = 4194304, MAX_ARCHIVE = LIMIT + 1024, BLOCK = 65536;
  const fail = () => { throw new Error('invalid archive'); };
  function crc32(bytes) {
    let v = -1;
    for (const byte of bytes) {
      v ^= byte;
      for (let bit = 0; bit < 8; bit++) v = (v >>> 1) ^ ((v & 1) ? 0xedb88320 : 0);
    }
    return (v ^ -1) >>> 0;
  }
  async function inflate(body, max) {
    if (typeof DecompressionStream !== 'function') throw new Error('browser not supported');
    const reader = new Blob([body]).stream().pipeThrough(new DecompressionStream('deflate')).getReader();
    const out = new Uint8Array(max);
    let at = 0;
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) return out.subarray(0, at);
        if (at + value.length > max) fail();
        out.set(value, at);
        at += value.length;
      }
    } finally { await reader.cancel().catch(() => {}); }
  }
  function generatorPrediction(out, to, length, family, state, add) {
    for (let i = 0; i < length; i += 4) {
      for (let j = 0; j < Math.min(4, length - i); j++) {
        const octet = (state >>> (8 * j)) & 255;
        const pos = to + i + j;
        out[pos] = add ? (out[pos] + octet) & 255 : octet;
      }
      if (family === 1) {
        state = (state ^ (state << 13)) >>> 0;
        state = (state ^ (state >>> 17)) >>> 0;
        state = (state ^ (state << 5)) >>> 0;
      } else {
        state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      }
    }
  }
  function phaseDecode(payload, size, adaptive, generators) {
    const out = new Uint8Array(size);
    const view = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
    let at = 0;
    function corrections(to, expected, end) {
      let prior = -1;
      while (at < end) {
        let delta = 0, c, used = 0;
        do {
          if (at >= end || used === 3) fail();
          c = payload[at++];
          delta |= (c & 127) << (7 * used++);
        } while (c & 128);
        if (used > 1 && c === 0) fail();
        prior += delta + 1;
        if (at >= end || prior >= expected) fail();
        out[to + prior] = payload[at++];
      }
    }
    function periodic(to, expected, end) {
      if (at + 3 > end) fail();
      const period = view.getUint16(at);
      at += 2;
      if (period < 1 || period > 512 || period > expected || at + period > end) fail();
      const table = payload.subarray(at, at + period);
      at += period;
      for (let i = 0; i < expected; i++) out[to + i] = table[i % period];
      corrections(to, expected, end);
    }
    function frame(to, expected, limit, split) {
      if (at + 5 > limit) fail();
      const mode = payload[at++], span = view.getUint32(at);
      at += 4;
      const end = at + span;
      if (end > limit) fail();
      if (mode === 0) {
        if (span !== expected) fail();
        out.set(payload.subarray(at, end), to);
        at = end;
        return;
      }
      if (mode === 2) {
        if (!split || expected < 8192) fail();
        for (let offset = 0; offset < expected; offset += 4096)
          frame(to + offset, Math.min(4096, expected - offset), end, false);
        if (at !== end) fail();
        return;
      }
      if (mode === 1) {
        periodic(to, expected, end);
        return;
      }
      if (!generators || (mode !== 3 && mode !== 4) || span < 5 || expected < 64 || span >= expected) fail();
      const family = payload[at++], state = view.getUint32(at);
      at += 4;
      if ((family !== 1 && family !== 2) || (family === 1 && state === 0)) fail();
      if (mode === 4) {
        periodic(to, expected, end);
        generatorPrediction(out, to, expected, family, state, true);
      } else {
        generatorPrediction(out, to, expected, family, state, false);
        corrections(to, expected, end);
      }
    }
    for (let to = 0; to < size; to += BLOCK)
      frame(to, Math.min(BLOCK, size - to), payload.length, adaptive);
    if (at !== payload.length) fail();
    return out;
  }
  async function unpack(bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.length < 17 || bytes.length > MAX_ARCHIVE ||
        bytes[0] !== 83 || bytes[1] !== 80 || bytes[2] !== 80 || bytes[3] !== 49 || bytes[5] !== 0) fail();
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const mode = bytes[4], nameSize = view.getUint16(6), size = view.getUint32(8), checksum = view.getUint32(12);
    if (mode > 7 || nameSize < 1 || nameSize > 255 || 16 + nameSize > bytes.length || size > LIMIT) fail();
    let name = new TextDecoder('utf-8', {fatal: true}).decode(bytes.subarray(16, 16 + nameSize));
    if (!name || /^ |[ .]$|[\/\\:<>"|?*\p{Cc}\p{Cf}]/u.test(name) ||
        /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]) *(?:\.|$)/i.test(name)) name = 'original.bin';
    let body = bytes.subarray(16 + nameSize);
    if (mode === 2 || mode === 3 || mode === 5 || mode === 7) body = await inflate(body, mode === 2 ? size : size + 5 * Math.ceil(size / BLOCK));
    const data = [1, 3, 4, 5, 6, 7].includes(mode) ? phaseDecode(body, size, mode >= 4, mode >= 6) : body;
    if (data.length !== size || crc32(data) !== checksum) fail();
    return {name, data};
  }
  globalThis.SimpleOfficeFile = Object.freeze({unpack});
  if (typeof document === 'undefined') return;
  const picker = document.querySelector('#sof-archive'), result = document.querySelector('#sof-result');
  const status = document.querySelector('#sof-status');
  let url;
  picker.addEventListener('change', async () => {
    const file = picker.files[0];
    result.hidden = true;
    if (url) URL.revokeObjectURL(url);
    if (!file) return;
    picker.disabled = true;
    status.textContent = 'Archiv wird geprüft …';
    try {
      if (file.size > MAX_ARCHIVE) fail();
      const {name, data} = await unpack(new Uint8Array(await file.arrayBuffer()));
      url = URL.createObjectURL(new Blob([data], {type: 'application/octet-stream'}));
      result.href = url;
      result.download = name;
      result.textContent = 'Original speichern: ' + name;
      result.hidden = false;
      status.textContent = 'Datei erfolgreich geprüft.';
    } catch (error) {
      status.textContent = error.message === 'browser not supported'
        ? 'Dieser Browser kann das komprimierte Archiv nicht öffnen. Verwende einen aktuellen Browser.'
        : 'Ungültiges oder beschädigtes Archiv. Es wurde keine Datei ausgegeben.';
    } finally { picker.disabled = false; }
  });
  window.addEventListener('pagehide', () => { if (url) URL.revokeObjectURL(url); });
})();