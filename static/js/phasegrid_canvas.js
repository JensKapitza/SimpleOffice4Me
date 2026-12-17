/* Verified in-memory CVB1 archive decoding. Never writes paths. */
(() => {
  'use strict';
  const DATA_LIMIT = 16 * 1024 * 1024, FRAME_LIMIT = DATA_LIMIT + 128 * 1024;
  const BLOCK = 4096, CAP = 384;
  const KERNELS = [[0, 1, 7, 31], [0, 5, 16, 63], [0, 4, 8, 19, 53, 117]];
  const utf8 = new TextDecoder('utf-8', {fatal: true, ignoreBOM: true});
  const fail = () => { throw new Error('Invalid PhaseGrid bundle'); };

  function reader(data) {
    let at = 0;
    function bytes(n) {
      if (!Number.isSafeInteger(n) || n < 0 || n > data.length - at) fail();
      const seq = data.subarray(at, at + n);
      at += n;
      return seq;
    }
    const byte = () => bytes(1)[0];
    return {bytes, byte, rest: () => bytes(data.length - at), done: () => at === data.length,
      integer(maximum) {
        let v = 0, scale = 1;
        for (let i = 0; i < 9; i++) {
          const octet = byte();
          v += (octet & 127) * scale;
          if (!Number.isSafeInteger(v) || v > maximum) fail();
          if (octet < 128) return v;
          scale *= 128;
        }
        fail();
      },
      u32() {
        const part = bytes(4);
        return new DataView(part.buffer, part.byteOffset, part.byteLength).getUint32(0);
      }
    };
  }

  function exact(a, b) {
    return a.length === b.length && a.every((byte, i) => byte === b[i]);
  }

  async function verified(data, expected) {
    const hash = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', data));
    if (!exact(hash, expected)) fail();
  }

  function nameOf(raw) {
    const name = utf8.decode(raw);
    if (!raw.length || raw.length > 127 || name !== name.trim() || name === '.' ||
        name === '..' || name.endsWith('.') || /[\/\\:<>"|?*\p{C}]/u.test(name) ||
        /^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])$/i.test(name.split('.')[0].trimEnd())) fail();
    return name;
  }

  // At most a few taps pass the block boundary. Keep byte buffers rather
  // than shifting an archive-sized integer or scanning the whole file per point.
  function drawing(r, length, taps) {
    const bits = length * 8, out = new Uint8Array(length + 15);
    let at = -1;
    const points = r.integer(Math.min(bits, CAP));
    for (let p = 0; p < points; p++) {
      at += 1 + r.integer(bits);
      if (at >= bits) fail();
      for (const tap of taps) {
        const bit = at + tap;
        out[bit >> 3] ^= 1 << (bit & 7);
      }
    }
    return out;
  }

  async function unpack(frame, {maxBytes = DATA_LIMIT, minEntries = 1, maxEntries = 64} = {}) {
    if (!(frame instanceof Uint8Array) || frame.length < 38 || frame.length > FRAME_LIMIT ||
        !exact(frame.subarray(0, 4), [67, 86, 66, 49])) fail();
    const body = frame.subarray(36);
    await verified(body, frame.subarray(4, 36));
    const r = reader(body), count = r.byte();
    if (count < minEntries || count > maxEntries) fail();
    const metadata = Array.from({length: count}, () => r.bytes(r.integer(1024)));
    if (!exact(r.bytes(4), [67, 86, 83, 48])) fail();
    const mode = r.byte(), announced = r.byte();
    if (mode > 4 || announced !== count) fail();
    const seen = new Set(), records = [];
    let total = 0;
    for (let i = 0; i < count; i++) {
      const name = nameOf(r.bytes(r.byte())), key = name.normalize('NFC').toLowerCase();
      if (seen.has(key)) fail();
      seen.add(key);
      const size = r.u32();
      total += size;
      if (total > maxBytes) fail();
      records.push({name, size, hash: r.bytes(32)});
    }
    let source = r;
    if (mode >= 2) {
      let fixed = null;
      if (mode !== 4) {
        const encoded = r.bytes(r.byte());
        fixed = KERNELS.find(taps => exact(encoded, taps));
        if (!fixed) fail();
      }
      const canvas = new Uint8Array(total);
      let carry = new Uint8Array(0);
      for (let at = 0; at < total; at += BLOCK) {
        const remaining = Math.min(BLOCK, total - at), tag = r.byte();
        if (!tag) {
          canvas.set(r.bytes(remaining), at);
          carry = new Uint8Array(0);
          continue;
        }
        if (mode === 4 ? tag > 2 * KERNELS.length : tag !== 1) fail();
        const taps = fixed || KERNELS[(tag - 1) >> 1];
        const drawn = drawing(r, remaining, taps), correction = drawing(r, remaining, [0]);
        for (let i = 0; i < remaining; i++) {
          canvas[at + i] = drawn[i] ^ correction[i] ^ (carry[i] || 0);
        }
        carry = (mode === 3 || (mode === 4 && !(tag & 1))) ? drawn.subarray(remaining) : new Uint8Array(0);
      }
      source = reader(canvas);
    }
    const result = [];
    for (const [i, record] of records.entries()) {
      let content;
      if (mode === 1) {
        const part = r.bytes(r.integer(FRAME_LIMIT));
        // The nested decoder allocates from its own header. Require it to
        // agree with the already bounded outer entry before decoding.
        if (part.length < 8 || new DataView(part.buffer, part.byteOffset).getUint32(4) !== record.size) fail();
        content = await globalThis.SimpleOfficePhaseGrid.unpack(part);
      } else {
        content = source.bytes(record.size);
      }
      if (content.length !== record.size) fail();
      await verified(content, record.hash);
      result.push({name: record.name, content, metadata: metadata[i]});
    }
    if (!r.done() || !source.done()) fail();
    return result;
  }

  globalThis.SimpleOfficePhaseGridCanvas = Object.freeze({unpack});
})();
