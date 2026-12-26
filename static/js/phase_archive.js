/* Unified SPG2 container; legacy archives remain readable. */
(() => {
  'use strict';
  const MAGIC = 'SPG2', LIMIT = 4 * 1024 * 1024, SINGLE_LIMIT = 16 * 1024 * 1024;
  const MAX = SINGLE_LIMIT + 128 * 1024 + 64;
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
    if (tag === 0 || tag === 1) return [await single(tag, body, tag === 0 ? SINGLE_LIMIT : LIMIT)];
    if (tag === 2) {
      return SimpleOfficePhaseGridCanvas.unpack(legacy('CVB1', body), {
        maxBytes:LIMIT, minEntries:2, maxEntries:8,
      });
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
  // Web Crypto only exposes one-shot digest(). Large RAW files require a
  // bounded-memory SHA-256 stream (FIPS 180-4, standard 32-bit rounds).
  const SHA_K = new Uint32Array([
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
  ]);
  const rotate = (value, n) => (value >>> n) | (value << (32 - n));
  class Sha256 {
    constructor() {
      this.state = new Uint32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
        0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
      this.block = new Uint8Array(64);
      this.schedule = new Uint32Array(64);
      this.length = 0;
      this.used = 0;
      this.done = false;
    }
    compress(bytes, at) {
      const w = this.schedule, h = this.state;
      for (let i = 0; i < 16; i++, at += 4) {
        w[i] = (bytes[at] << 24) | (bytes[at+1] << 16) | (bytes[at+2] << 8) | bytes[at+3];
      }
      for (let i = 16; i < 64; i++) {
        const a = w[i-15], b = w[i-2];
        w[i] = w[i-16] + (rotate(a,7) ^ rotate(a,18) ^ (a >>> 3)) +
          w[i-7] + (rotate(b,17) ^ rotate(b,19) ^ (b >>> 10));
      }
      let [a,b,c,d,e,f,g,j] = h;
      for (let i = 0; i < 64; i++) {
        const t1 = (j + (rotate(e,6) ^ rotate(e,11) ^ rotate(e,25)) +
          ((e & f) ^ (~e & g)) + SHA_K[i] + w[i]) | 0;
        const t2 = ((rotate(a,2) ^ rotate(a,13) ^ rotate(a,22)) +
          ((a & b) ^ (a & c) ^ (b & c))) | 0;
        j = g; g = f; f = e; e = (d + t1) | 0;
        d = c; c = b; b = a; a = (t1+t2) | 0;
      }
      h[0] += a; h[1] += b; h[2] += c; h[3] += d;
      h[4] += e; h[5] += f; h[6] += g; h[7] += j;
    }
    update(bytes) {
      if (this.done) fail();
      this.length += bytes.length;
      let at = 0;
      if (this.used) {
        const take = Math.min(64 - this.used, bytes.length);
        this.block.set(bytes.subarray(0,take), this.used);
        this.used += take;
        at = take;
        if (this.used === 64) { this.compress(this.block,0); this.used = 0; }
      }
      while (at + 64 <= bytes.length) { this.compress(bytes,at); at += 64; }
      if (at < bytes.length) {
        this.block.set(bytes.subarray(at),0);
        this.used = bytes.length - at;
      }
    }
    digest() {
      if (this.done) fail();
      this.done = true;
      const end = this.block;
      end.fill(0,this.used);
      end[this.used] = 128;
      if (this.used >= 56) { this.compress(end,0); end.fill(0); }
      const view = new DataView(end.buffer);
      view.setUint32(56,Math.floor(this.length / 0x20000000));
      view.setUint32(60,(this.length * 8) >>> 0);
      this.compress(end,0);
      const output = new Uint8Array(32), result = new DataView(output.buffer);
      for (let i = 0; i < 8; i++) result.setUint32(i*4,this.state[i]);
      return output;
    }
  }

  const RAW_LIMIT = 150 * 1024 * 1024, CHUNK = 1024 * 1024, HASH_SLICE = 256 * 1024, RAW_HEADER_MAX = 37 + 1 + 255 + 38;
  const FILE_LIMIT = SINGLE_LIMIT + 128 * 1024; // Existing picker limit for legacy/group/compressed files.
  function unsupported() {
    const error = new RangeError('unsupported archive size or method');
    error.code = 'archive-size-unsupported';
    throw error;
  }
  const equalDigest = (actual, expected) => actual.every((value,i) => value === expected[i]);
  // The canonical server writer NFC-normalizes and escapes controls and
  // reserved device names. Never silently rewrite a name in a large frame.
  const rawNameDecoder = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true});
  function canonicalRawName(bytes) {
    const name = safeName(rawNameDecoder.decode(bytes)), encoded = encoder.encode(name);
    if (name.normalize('NFC') !== name || encoded.length !== bytes.length ||
        !encoded.every((value,i) => value === bytes[i]) || /^CON[Iİı]N\$ *(?:\.|$)/i.test(name)) fail();
    return name;
  }
  async function sliceBytes(file, start, end) {
    const bytes = new Uint8Array(await file.slice(start,end).arrayBuffer());
    if (bytes.length !== end-start) fail();
    return bytes;
  }
  async function unpackFile(file, fallback = 'original.bin', isCurrent = () => true, onProgress = () => {}) {
    if (!Number.isSafeInteger(file.size) || file.size < 4) fail();
    if (file.size > RAW_LIMIT + RAW_HEADER_MAX) unsupported();
    if (file.size > SINGLE_LIMIT) {
      const prefix = await sliceBytes(file,0,Math.min(file.size,RAW_HEADER_MAX));
      if (!isCurrent()) fail();
      if (magic(prefix) === MAGIC && prefix[36] === 0) {
        const length = prefix[37], start = 38 + length, payload = start + 38;
        if (!length || prefix.length < payload) fail();
        const size = new DataView(prefix.buffer,prefix.byteOffset + start).getUint32(0);
        if (size > SINGLE_LIMIT) {
          if (size > RAW_LIMIT || prefix[start+36] !== 0 || prefix[start+37] !== 0) unsupported();
          if (file.size !== payload + size) fail();
          const name = canonicalRawName(prefix.subarray(38,start));
          const outer = new Sha256(), inner = new Sha256();
          outer.update(prefix.subarray(36,payload));
          for (let at = payload; at < file.size; at += CHUNK) {
            if (!isCurrent()) fail();
            const bytes = await sliceBytes(file,at,Math.min(at+CHUNK,file.size));
            if (!isCurrent()) fail();
            for (let offset = 0; offset < bytes.length; offset += HASH_SLICE) {
              const end = Math.min(offset+HASH_SLICE,bytes.length);
              const part = bytes.subarray(offset,end);
              outer.update(part); inner.update(part);
              if (end === bytes.length) onProgress(at+end-payload,size);
              // A task yield (not just a microtask) gives browsers an
              // opportunity to process native cancel, even with cached reads.
              await new Promise(resolve => setTimeout(resolve,0));
              if (!isCurrent()) fail();
            }
          }
          if (!equalDigest(outer.digest(),prefix.subarray(4,36)) ||
              !equalDigest(inner.digest(),prefix.subarray(start+4,start+36)) || !isCurrent()) fail();
          return [{name,content:file.slice(payload,file.size,'application/octet-stream'),metadata:empty}];
        }
      }
    }
    if (file.size > FILE_LIMIT) unsupported();
    if (!isCurrent()) fail();
    const bytes = new Uint8Array(await file.arrayBuffer());
    if (!isCurrent()) fail();
    return unpack(bytes,fallback);
  }
  globalThis.SimpleOfficeArchive = Object.freeze({unpack, unpackFile, MAX});
})();
