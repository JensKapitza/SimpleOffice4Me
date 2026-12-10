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
  function phaseDecode(payload, size) {
    const out = new Uint8Array(size);
    const view = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
    let at = 0;
    for (let to = 0; to < size; to += BLOCK) {
      const expected = Math.min(BLOCK, size - to);
      if (at + 5 > payload.length) fail();
      const mode = payload[at++], span = view.getUint32(at);
      at += 4;
      const end = at + span;
      if (end > payload.length) fail();
      if (mode === 0) {
        if (span !== expected) fail();
        out.set(payload.subarray(at, end), to);
        at = end;
        continue;
      }
      if (mode !== 1 || span < 3) fail();
      const period = view.getUint16(at);
      at += 2;
      if (period < 1 || period > 512 || period > expected || at + period > end) fail();
      const table = payload.subarray(at, at + period);
      at += period;
      for (let i = 0; i < expected; i++) out[to + i] = table[i % period];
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
    if (at !== payload.length) fail();
    return out;
  }
  async function unpack(bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.length < 17 || bytes.length > MAX_ARCHIVE ||
        bytes[0] !== 83 || bytes[1] !== 80 || bytes[2] !== 80 || bytes[3] !== 49 || bytes[5] !== 0) fail();
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const mode = bytes[4], nameSize = view.getUint16(6), size = view.getUint32(8), checksum = view.getUint32(12);
    if (mode > 3 || nameSize < 1 || nameSize > 255 || 16 + nameSize > bytes.length || size > LIMIT) fail();
    let name = new TextDecoder('utf-8', {fatal: true}).decode(bytes.subarray(16, 16 + nameSize));
    if (!name || /^ |[ .]$|[\/\\:<>"|?*\p{Cc}\p{Cf}]/u.test(name) ||
        /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]) *(?:\.|$)/i.test(name)) name = 'original.bin';
    let body = bytes.subarray(16 + nameSize);
    if (mode === 2 || mode === 3) body = await inflate(body, mode === 2 ? size : size + 5 * Math.ceil(size / BLOCK));
    const data = mode === 1 || mode === 3 ? phaseDecode(body, size) : body;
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