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
  function pdfFromLayout(bytes, size) {
    if (bytes.length < 28 || bytes[0] !== 76 || bytes[1] !== 90 || bytes[2] !== 87 || bytes[3] !== 80 ||
        bytes[4] > 2 || bytes[5] || bytes[6] || bytes[7]) fail();
    const kind = bytes[4], view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const entries = view.getUint32(8), literals = view.getUint32(12), codes = view.getUint32(16);
    const highLength = view.getUint32(20), tails = view.getUint32(24), stride = Math.ceil(codes / 8);
    const expectedHigh = kind === 0 ? codes : kind === 1 ? Math.ceil(codes / 2) : 4 * stride;
    const metadataEnd = 28 + 12 * entries, literalEnd = metadataEnd + literals;
    const codeEnd = literalEnd + codes, highEnd = codeEnd + highLength;
    if (!entries || entries > 4096 || literals > size || codes > size || tails > size ||
        highLength !== expectedHigh || highEnd + tails !== bytes.length) fail();

    const out = new Uint8Array(size);
    let at = 0, plain = metadataEnd, index = 0, tail = highEnd;
    function put(value) {
      if (at >= size) fail();
      out[at++] = value;
    }
    function append(start, length) {
      if (length > size - at) fail();
      out.set(bytes.subarray(start, start + length), at);
      at += length;
    }
    function high(i) {
      if (kind === 0) return bytes[codeEnd + i];
      if (kind === 1) return (bytes[codeEnd + Math.floor(i / 2)] >>> (i % 2 ? 0 : 4)) & 15;
      let v = 0;
      for (let bit = 0; bit < 4; bit++)
        v |= ((bytes[codeEnd + bit * stride + Math.floor(i / 8)] >>> (7 - i % 8)) & 1) << bit;
      return v;
    }

    for (let offset = 28; offset < metadataEnd; offset += 12) {
      const skip = view.getUint32(offset), count = view.getUint32(offset + 4), rest = view.getUint32(offset + 8);
      if (skip > literalEnd - plain || count < 2 || count > codes - index || rest > bytes.length - tail) fail();
      append(plain, skip);
      plain += skip;
      let width = 9, next = 258, first = true, acc = 0, bits = 0;
      for (let i = 0; i < count; i++, index++) {
        const code = bytes[literalEnd + index] | (high(index) << 8);
        if ((i === 0 && code !== 256) || (code === 257) !== (i === count - 1) ||
            code >= (1 << width) || code > next || (first && code > 257)) fail();
        acc = (acc << width) | code;
        bits += width;
        while (bits >= 8) {
          bits -= 8;
          put(acc >>> bits);
          acc &= (1 << bits) - 1;
        }
        if (code === 256) {
          width = 9; next = 258; first = true;
        } else if (first) first = false;
        else if (code !== 257 && next < 4096) {
          next++;
          if (width < 12 && next === (1 << width) - 1) width++;
        }
      }
      const padded = bits ? 1 : 0;
      if (bits) {
        if (!rest || bytes[tail] >= (1 << (8 - bits))) fail();
        put((acc << (8 - bits)) | bytes[tail]);
      }
      append(tail + padded, rest - padded);
      tail += rest;
    }
    append(plain, literalEnd - plain);
    if (at !== size || index !== codes || tail !== bytes.length) fail();
    return out;
  }

  async function pdfArchive(body, size, mode) {
    const max = 2 * size + 4096;
    if (mode === 8) return pdfFromLayout(await inflate(body, max), size);
    if (body.length < 6) fail();
    const view = new DataView(body.buffer, body.byteOffset, body.byteLength);
    const layoutSize = view.getUint32(0), submode = body[4];
    if (layoutSize < 28 || layoutSize > max || ![1, 4, 6].includes(submode)) fail();
    const stream = await inflate(body.subarray(5), layoutSize + 5 * Math.ceil(layoutSize / BLOCK));
    return pdfFromLayout(phaseDecode(stream, layoutSize, submode >= 4, submode === 6), size);
  }

  async function unpack(bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.length < 17 || bytes.length > MAX_ARCHIVE ||
        bytes[0] !== 83 || bytes[1] !== 80 || bytes[2] !== 80 || bytes[3] !== 49 || bytes[5] !== 0) fail();
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const mode = bytes[4], nameSize = view.getUint16(6), size = view.getUint32(8), checksum = view.getUint32(12);
    if (mode > 9 || nameSize < 1 || nameSize > 255 || 16 + nameSize > bytes.length || size > LIMIT) fail();
    let name = new TextDecoder('utf-8', {fatal: true}).decode(bytes.subarray(16, 16 + nameSize));
    if (!name || /^ |[ .]$|[\/\\:<>"|?*\p{Cc}\p{Cf}]/u.test(name) ||
        /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]) *(?:\.|$)/i.test(name)) name = 'original.bin';
    let body = bytes.subarray(16 + nameSize);
    if (mode === 2 || mode === 3 || mode === 5 || mode === 7) body = await inflate(body, mode === 2 ? size : size + 5 * Math.ceil(size / BLOCK));
    const data = mode >= 8 ? await pdfArchive(body, size, mode)
      : [1, 3, 4, 5, 6, 7].includes(mode) ? phaseDecode(body, size, mode >= 4, mode >= 6) : body;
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