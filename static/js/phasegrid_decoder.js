/* PhaseGrid experiment: lossless, network-free decoder for SPG1. */
(() => {
  'use strict';
  const LIMIT = 16 * 1024 * 1024, HEADER = 41;
  const fail = () => { throw new Error('Invalid PhaseGrid archive'); };
  function width(k, count) {
    return Math.ceil(((BigInt(k) ** BigInt(count)) - 1n).toString(2).length / 8);
  }
  function group(k) {
    let count = 1, bytes = 1;
    for (let n = 2; n <= 96; n++) {
      const w = width(k, n);
      if (w * count < bytes * n) { count = n; bytes = w; }
    }
    return [count, bytes];
  }
  function symbols(data, size) {
    const tag = data[0];
    if (tag === 0 && data.length === size + 1) return data.slice(1);
    if (tag === 1 && data.length === 2 && size > 1) return new Uint8Array(size).fill(data[1]);
    const k = data[1];
    if (tag !== 2 || k < 2 || k > 64 || data.length < 2 + k) fail();
    for (let i = 1; i < k; i++) if (data[i + 1] >= data[i + 2]) fail();
    const [count, bytes] = group(k);
    const last = size % count;
    if (data.length !== 2 + k + Math.floor(size / count) * bytes + (last ? width(k, last) : 0)) fail();
    const radix = BigInt(k), out = new Uint8Array(size);
    let at = 2 + k;
    for (let start = 0; start < size; start += count) {
      const n = Math.min(count, size - start), w = n === count ? bytes : width(k, n);
      let value = 0n;
      for (let i = 0; i < w; i++) value = (value << 8n) | BigInt(data[at++]);
      for (let off = start + n - 1; off >= start; off--) {
        out[off] = data[2 + Number(value % radix)];
        value /= radix;
      }
      if (value) fail();
    }
    return out;
  }
  function draw(period, points) {
    const out = new Uint8Array(period);
    for (let i = 0; i < period; i++) {
      const left = Math.floor(i * points.length / period), fraction = (i * points.length) % period;
      const first = points[left], next = points[(left + 1) % points.length];
      const delta = ((next - first + 128) & 255) - 128;
      out[i] = first + Math.floor((delta * fraction + Math.floor(period / 2)) / period);
    }
    return out;
  }
  async function unpack(data) {
    if (!(data instanceof Uint8Array) || data.length <= HEADER || data.length > LIMIT + HEADER + 1 ||
        data[0] !== 83 || data[1] !== 80 || data[2] !== 71 || data[3] !== 49) fail();
    const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const size = view.getUint32(4), count = data[40], tables = [];
    if (size > LIMIT || count > 3) fail();
    if (count === 3) {
      if (typeof globalThis.SimpleOfficePhaseGridLogger?.unpack !== 'function') fail();
      const restored = await globalThis.SimpleOfficePhaseGridLogger.unpack(data.subarray(HEADER));
      if (restored.length !== size) fail();
      const digest = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', restored));
      for (let i = 0; i < 32; i++) if (digest[i] !== data[8 + i]) fail();
      return restored;
    }
    let at = HEADER;
    for (let i = 0; i < count; i++) {
      if (at + 2 >= data.length) fail();
      const tag = view.getUint16(at), p = tag & 0x7fff;
      at += 2;
      if (p < 4 || p > Math.min(512, size)) fail();
      if (!(tag & 0x8000)) {
        if (at + p >= data.length) fail();
        tables.push(data.subarray(at, at + p));
        at += p;
        continue;
      }
      const q = data[at++];
      if (![4, 8, 16, 32, 64].includes(q) || q >= p || at + q + 2 >= data.length) fail();
      const table = draw(p, data.subarray(at, at + q));
      at += q;
      const extra = view.getUint16(at);
      at += 2;
      if (extra > p || at + extra >= data.length) fail();
      if (extra) {
        const correction = symbols(data.subarray(at, at + extra), p);
        for (let j = 0; j < p; j++) table[j] += correction[j];
      }
      at += extra;
      tables.push(table);
    }
    if (tables.length === 2 && tables[0].length === tables[1].length) fail();
    const result = symbols(data.subarray(at), size);
    for (const phase of tables) for (let i = 0; i < size; i++) result[i] += phase[i % phase.length];
    const digest = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', result));
    for (let i = 0; i < 32; i++) if (digest[i] !== data[8 + i]) fail();
    return result;
  }
  globalThis.SimpleOfficePhaseGrid = Object.freeze({unpack});
})();
