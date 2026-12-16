/* Unified SPG2 container; legacy archives remain readable. */
(() => {
  'use strict';
  const MAGIC = 'SPG2', LIMIT = 4 * 1024 * 1024, MAX = 16 * 1024 * 1024 + 128 * 1024 + 64;
  const encoder = new TextEncoder(), decoder = new TextDecoder('utf-8', {fatal:true});
  const empty = new Uint8Array();
  const fail = () => { throw new Error('invalid archive'); };
  const magic = bytes => String.fromCharCode(...bytes.subarray(0, 4));
  function legacy(tag, body) {
    const bytes = new Uint8Array(4 + body.length);
    bytes.set(encoder.encode(tag));
    bytes.set(body, 4);
    return bytes;
  }
  function safeName(name) {
    if (!name || /^ |[ .]$|[\/\\:<>"|?*\p{Cc}\p{Cf}]/u.test(name) ||
        /^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]) *(?:\.|$)/i.test(name) ||
        encoder.encode(name).length > 255) fail();
    return name;
  }
  async function frame(bytes) {
    if (magic(bytes) !== MAGIC || bytes.length < 38) fail();
    const digest = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', bytes.subarray(36)));
    if (!digest.every((value, i) => value === bytes[i + 4])) fail();
    return [bytes[36], bytes.subarray(37)];
  }
  async function single(tag, body, remaining) {
    if (tag === 0) {
      const length = body[0], start = 1 + length;
      if (!length || body.length < start + 5 || new DataView(body.buffer, body.byteOffset + start).getUint32(0) > remaining) fail();
      const name = safeName(decoder.decode(body.subarray(1, start)));
      return {name, content: await SimpleOfficePhaseGrid.unpack(legacy('SPG1', body.subarray(start))), metadata:empty};
    }
    if (tag === 1) {
      if (body.length < 13 || new DataView(body.buffer, body.byteOffset).getUint32(4) > remaining) fail();
      const entry = await SimpleOfficeFile.unpack(legacy('SPP1', body));
      return {name: safeName(entry.name), content:entry.data, metadata:empty};
    }
    fail();
  }
  async function unpack(bytes, fallback = 'original.bin') {
    if (!(bytes instanceof Uint8Array) || bytes.length < 4 || bytes.length > MAX) fail();
    const format = magic(bytes);
    if (format === 'SPG1') {
      let name;
      try { name = safeName(fallback.replace(/\.phasegrid$/i, '')); }
      catch (_) { name = 'original.bin'; }
      return [{name, content:await SimpleOfficePhaseGrid.unpack(bytes), metadata:empty}];
    }
    if (format === 'SPP1') {
      const {name, data} = await SimpleOfficeFile.unpack(bytes);
      return [{name, content:data, metadata:empty}];
    }
    if (format === 'CVB1') return SimpleOfficePhaseGridCanvas.unpack(bytes);
    const [tag, body] = await frame(bytes);
    if (tag === 0 || tag === 1) return [await single(tag, body, LIMIT)];
    if (tag === 2) {
      const entries = await SimpleOfficePhaseGridCanvas.unpack(legacy('CVB1', body));
      if (entries.length < 2 || entries.length > 8 || entries.reduce((sum, item) => sum + item.content.length, 0) > LIMIT) fail();
      return entries;
    }
    const count = body[0];
    if (tag !== 3 || !count || count < 2 || count > 8) fail();
    const view = new DataView(body.buffer, body.byteOffset, body.byteLength);
    const entries = [], seen = new Set();
    let at = 1, remaining = LIMIT;
    for (let i = 0; i < count; i++) {
      if (at + 4 > body.length) fail();
      const size = view.getUint32(at);
      at += 4;
      if (size < 38 || at + size > body.length) fail();
      const [method, payload] = await frame(body.subarray(at, at + size));
      const entry = await single(method, payload, remaining);
      const key = entry.name.normalize('NFC').toLowerCase();
      if (seen.has(key)) fail();
      seen.add(key);
      entries.push(entry);
      remaining -= entry.content.length;
      at += size;
    }
    if (at !== body.length) fail();
    return entries;
  }
  globalThis.SimpleOfficeArchive = Object.freeze({unpack, MAX});
})();
