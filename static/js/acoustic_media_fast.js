/* Fast acoustic media transport (Quick Share). Additive to the reliable
 * 16 KiB profile in acoustic_media_codec.js, which stays frozen.
 *
 * Wire format v2 ('SM' + 0x03) is deliberately separate from the slow
 * profile, whose start marker moved to 0x02 in the meantime; the fast
 * magic stays distinct so the two framings can never be confused.
 * A receiver in the wrong profile fails loudly (no signal), never
 * silently.
 *
 * Honest physics (see the §24 multi-perspective review for PR #1537):
 * 20 kHz of usable band at 48 kHz sampling caps the channel at about
 * 133 kbit/s Shannon capacity at 20 dB SNR, so 200-400 kbit/s net and
 * "100 MB in 35-55 minutes" are not achievable over a phone
 * speaker/microphone. Derived net rates of this profile:
 * QPSK ~27 kbit/s, QAM-16 ~54 kbit/s (ideal, quiet room, 1 m).
 * 100 MB therefore takes about 8 h (QPSK) or about 4 h (QAM-16).
 * duration() is the single source of that number; the UI must never
 * promise anything faster.
 *
 * Design: OFDM, 256-point FFT at 48 kHz (512 at 96 kHz), 96 data
 * carriers + 8 pilots + 2 guard bins, 6.0 ms symbols (5.333 ms +
 * 0.667 ms cyclic prefix), Reed-Solomon RS(255,223) + byte
 * interleaving depth 8, CRC32 per frame, SHA-256 over the whole file.
 * Streaming only: the sender reads File.slice() chunks, the receiver
 * gets verified chunks via onChunk and never holds the file in RAM.
 * mediaType() and the CRC32 table are duplicated from the slow codec
 * on purpose, so this module stays independent of the frozen file.
 */
(function (root) {
  'use strict';
  const LIMIT_FAST = 100 * 1024 * 1024;
  const MAGIC = [0x53, 0x4d, 0x03];
  const META_FAST = 56, CHUNK = 1784, HEADER = 16;
  const RS_DATA = 223, RS_TOTAL = 255, RS_PARITY = 32, RS_BLOCKS = 8;
  const FRAME = HEADER + RS_BLOCKS * RS_TOTAL + 4;
  const SYMBOL_MS = 6, BEACON_EVERY = 1667, PREAMBLE_SYMBOLS = 4, BEACON_SYMBOLS = 2;
  const MODES = {qpsk: 2, qam16: 4};
  const validMode = mode => mode === 'qpsk' || mode === 'qam16';
  const crcTable = Uint32Array.from({length: 256}, (_, n) => {
    for (let b = 0; b < 8; b++) n = n & 1 ? (n >>> 1) ^ 0xedb88320 : n >>> 1;
    return n >>> 0;
  });
  const crc = (bytes, end) => {
    let v = 0xffffffff;
    for (let i = 0; i < end; i++) v = (v >>> 8) ^ crcTable[(v ^ bytes[i]) & 255];
    return (v ^ 0xffffffff) >>> 0;
  };
  const same = (a, b) => a.length === b.length && a.every((byte, i) => byte === b[i]);
  const magic = (bytes, data, at = 0) => data.every((v, j) => bytes[at + j] === v);

  function mediaType(bytes) {
    if (magic(bytes, [255, 216, 255])) return ['image/jpeg', 'foto.jpg'];
    if (magic(bytes, [137, 80, 78, 71, 13, 10, 26, 10])) return ['image/png', 'bild.png'];
    if (magic(bytes, [82, 73, 70, 70]) && magic(bytes, [87, 69, 66, 80], 8)) return ['image/webp', 'bild.webp'];
    if (magic(bytes, [79, 103, 103, 83])) return ['audio/ogg', 'audio.ogg'];
    if (magic(bytes, [73, 68, 51]) || (bytes.length > 3 && bytes[0] === 255 &&
        (bytes[1] & 224) === 224 && (bytes[1] & 24) !== 8 && (bytes[1] & 6) === 2)) {
      return ['audio/mpeg', 'audio.mp3'];
    }
    return null;
  }

  /* Small synchronous SHA-256 (FIPS 180-4). The slow codec uses
   * crypto.subtle on a whole buffer; the fast path hashes incrementally
   * over streamed chunks, so it needs a streaming digest. */
  const SHA_K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2];
  const rotr = (x, n) => (x >>> n) | (x << (32 - n));
  class Sha256 {
    constructor() {
      this.h = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
      this.buf = new Uint8Array(64); this.len = 0; this.total = 0;
    }
    update(bytes) {
      for (let i = 0; i < bytes.length; i++) {
        this.buf[this.len++] = bytes[i]; this.total++;
        if (this.len === 64) { this.block(this.buf); this.len = 0; }
      }
      return this;
    }
    block(b) {
      const w = new Uint32Array(64), h = this.h;
      for (let i = 0; i < 16; i++) w[i] = (b[i * 4] << 24) | (b[i * 4 + 1] << 16) | (b[i * 4 + 2] << 8) | b[i * 4 + 3];
      for (let i = 16; i < 64; i++) {
        const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
        const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
      }
      let [a, bb, c, d, e, f, g, hh] = h;
      for (let i = 0; i < 64; i++) {
        const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (hh + S1 + ch + SHA_K[i] + w[i]) | 0;
        const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const maj = (a & bb) ^ (a & c) ^ (bb & c);
        const t2 = (S0 + maj) | 0;
        hh = g; g = f; f = e; e = (d + t1) | 0; d = c; c = bb; bb = a; a = (t1 + t2) | 0;
      }
      for (let i = 0; i < 8; i++) h[i] = (h[i] + [a, bb, c, d, e, f, g, hh][i]) | 0;
    }
    digest() {
      const bits = this.total * 8, tail = new Uint8Array(64);
      tail[0] = 0x80;
      const pad = this.len < 56 ? 56 - this.len : 120 - this.len;
      this.update(tail.subarray(0, pad));
      const end = new Uint8Array(8);
      for (let i = 0; i < 8; i++) end[i] = (bits / 2 ** (56 - i * 8)) & 255;
      this.update(end);
      const out = new Uint8Array(32);
      for (let i = 0; i < 8; i++) {
        out[i * 4] = this.h[i] >>> 24; out[i * 4 + 1] = this.h[i] >>> 16;
        out[i * 4 + 2] = this.h[i] >>> 8; out[i * 4 + 3] = this.h[i];
      }
      return out;
    }
  }
  const sha256 = bytes => new Sha256().update(bytes).digest();

  /* Galois field GF(256), primitive polynomial 0x11d, generator 2. */
  const GF_EXP = new Uint8Array(512), GF_LOG = new Uint8Array(256);
  {
    let x = 1;
    for (let i = 0; i < 255; i++) { GF_EXP[i] = x; GF_LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; }
    for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
  }
  const gfMul = (a, b) => a && b ? GF_EXP[GF_LOG[a] + GF_LOG[b]] : 0;
  const gfDiv = (a, b) => {
    if (!a) return 0;
    if (!b) throw Error('rs');
    return GF_EXP[(GF_LOG[a] - GF_LOG[b] + 255) % 255];
  };
  const gfPow = (a, e) => (a ? GF_EXP[(GF_LOG[a] * e) % 255] : 0);

  /* Reed-Solomon RS(255,223) over GF(256), 32 parity symbols, corrects
   * up to 16 symbol errors per block. Generator g(x) = prod (x + a^i),
   * i = 0..31, stored in descending degree order. */
  const RS_GEN = (() => {
    let gen = [1];
    for (let i = 1; i <= RS_PARITY; i++) {
      const next = new Array(gen.length + 1).fill(0);
      for (let j = 0; j < gen.length; j++) { next[j] ^= gen[j]; next[j + 1] ^= gfMul(gen[j], GF_EXP[i]); }
      gen = next;
    }
    return gen;
  })();
  function rsEncode(msg) {
    const out = new Uint8Array(RS_TOTAL);
    out.set(msg);
    for (let i = 0; i < RS_DATA; i++) {
      const coef = out[i];
      if (!coef) continue;
      for (let j = 0; j <= RS_PARITY; j++) out[i + j] ^= gfMul(RS_GEN[j], coef);
    }
    const codeword = new Uint8Array(RS_TOTAL);
    codeword.set(msg, 0);
    codeword.set(out.subarray(RS_DATA), RS_DATA);
    return codeword;
  }
  function rsSyndromes(recv) {
    const syn = new Uint8Array(RS_PARITY);
    for (let i = 0; i < RS_PARITY; i++) {
      let acc = 0;
      for (let j = 0; j < RS_TOTAL; j++) acc = gfMul(acc, GF_EXP[i + 1]) ^ recv[j];
      syn[i] = acc;
    }
    return syn;
  }
  function rsDecode(recv) {
    const syn = rsSyndromes(recv);
    if (syn.every(v => v === 0)) return recv.slice(0, RS_DATA);
    /* Berlekamp-Massey: error locator polynomial, ascending coefficients.
     * b tracks the discrepancy from the iteration where the locator was
     * last replaced; it is a scalar, not a polynomial coefficient. */
    let locator = new Uint8Array([1]), prev = new Uint8Array([1]), shift = 1, degree = 0, b = 1;
    for (let n = 0; n < RS_PARITY; n++) {
      let discrepancy = syn[n];
      for (let i = 1; i <= degree; i++) discrepancy ^= gfMul(locator[i], syn[n - i]);
      if (discrepancy === 0) { shift++; continue; }
      const next = locator.slice();
      const scale = gfDiv(discrepancy, b);
      const padded = new Uint8Array(Math.max(next.length, prev.length + shift));
      padded.set(next);
      for (let i = 0; i < prev.length; i++) padded[i + shift] ^= gfMul(prev[i], scale);
      if (2 * degree <= n) {
        prev = locator.slice();
        b = discrepancy;
        degree = n + 1 - degree;
        shift = 1;
      } else shift++;
      locator = padded;
    }
    const locatorLen = degree + 1;
    /* Chien search: Lambda(a^i) = 0 exactly when i = p + 1 (mod 255)
     * for an error at codeword position p (0 = first byte). */
    const positions = [];
    for (let i = 0; i < RS_TOTAL; i++) {
      let acc = 0;
      for (let j = 0; j < locatorLen; j++) acc ^= gfMul(locator[j], gfPow(GF_EXP[i], j));
      if (acc === 0) positions.push((i + RS_TOTAL - 1) % RS_TOTAL);
    }
    if (positions.length !== degree || degree > RS_PARITY / 2) return null;
    /* Forney: error magnitudes from the error evaluator polynomial. */
    const evaluator = new Uint8Array(RS_PARITY);
    for (let i = 0; i < RS_PARITY; i++) {
      let acc = 0;
      for (let j = 0; j <= Math.min(i, degree); j++) acc ^= gfMul(syn[i - j], locator[j]);
      evaluator[i] = acc;
    }
    const fixed = recv.slice();
    for (const pos of positions) {
      const xInv = GF_EXP[(255 - (RS_TOTAL - 1 - pos)) % 255];
      let omega = 0;
      for (let i = 0; i < evaluator.length; i++) omega ^= gfMul(evaluator[i], gfPow(xInv, i));
      let lambdaPrime = 0;
      for (let j = 1; j < locatorLen; j += 2) lambdaPrime ^= gfMul(locator[j], gfPow(xInv, j - 1));
      if (lambdaPrime === 0) return null;
      fixed[pos] ^= gfDiv(omega, lambdaPrime);
    }
    return rsSyndromes(fixed).every(v => v === 0) ? fixed.slice(0, RS_DATA) : null;
  }

  /* Radix-2 FFT, in place. inverse=true is the IFFT (1/N scaling).
   * Forward uses exp(-2i pi), inverse exp(+2i pi). */
  function fft(re, im, inverse) {
    const n = re.length;
    for (let i = 1, j = 0; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) {
        const tr = re[i]; re[i] = re[j]; re[j] = tr;
        const ti = im[i]; im[i] = im[j]; im[j] = ti;
      }
    }
    for (let len = 2; len <= n; len <<= 1) {
      const ang = (inverse ? 2 : -2) * Math.PI / len;
      const wr = Math.cos(ang), wi = Math.sin(ang);
      for (let i = 0; i < n; i += len) {
        let cwr = 1, cwi = 0;
        for (let k = 0; k < len / 2; k++) {
          const ur = re[i + k], ui = im[i + k];
          const vr = re[i + k + len / 2] * cwr - im[i + k + len / 2] * cwi;
          const vi = re[i + k + len / 2] * cwi + im[i + k + len / 2] * cwr;
          re[i + k] = ur + vr; im[i + k] = ui + vi;
          re[i + k + len / 2] = ur - vr; im[i + k + len / 2] = ui - vi;
          const nwr = cwr * wr - cwi * wi; cwi = cwr * wi + cwi * wr; cwr = nwr;
        }
      }
    }
    if (inverse) for (let i = 0; i < n; i++) { re[i] /= n; im[i] /= n; }
  }

  /* Deterministic preamble/beacon pattern bits (xorshift32, fixed seed),
   * identical on sender and receiver. */
  function patternBits(count) {
    const bits = new Uint8Array(count);
    let s = 0x9e3779b9;
    for (let i = 0; i < count; i++) {
      s ^= s << 13; s ^= s >>> 17; s ^= s << 5; s >>>= 0;
      bits[i] = (s >>> 31) & 1;
    }
    return bits;
  }

  function profile(rate, mode) {
    if (!validMode(mode) || !Number.isInteger(rate) || rate < 32000 || rate > 96000 || rate % 50 !== 0) {
      throw Error('rate');
    }
    const scale = rate === 96000 ? 2 : 1;
    const n = 256 * scale, cp = 32 * scale, symbol = n + cp;
    const slots = 104 * scale, dataBins = [], pilotBins = [];
    for (let i = 0; i < slots; i++) {
      if (i % 13 === 0) pilotBins.push(12 + i); else dataBins.push(12 + i);
    }
    const bits = MODES[mode], bitsPerSymbol = dataBins.length * bits;
    const symbolsPerFrame = Math.ceil(FRAME * 8 / bitsPerSymbol);
    return {rate, mode, scale, n, cp, symbol, dataBins, pilotBins, bits, bitsPerSymbol, symbolsPerFrame,
      symbolSeconds: symbol / rate, frameSeconds: symbolsPerFrame * symbol / rate};
  }

  const QAM_LEVELS = [-3, -1, 3, 1];
  function constellation(bits, at, mode) {
    if (mode === 'qpsk') {
      return [(bits[at] ? 1 : -1) / Math.SQRT2, (bits[at + 1] ? 1 : -1) / Math.SQRT2];
    }
    const vI = (bits[at] << 1) | bits[at + 1], vQ = (bits[at + 2] << 1) | bits[at + 3];
    return [QAM_LEVELS[vI] / Math.sqrt(10), QAM_LEVELS[vQ] / Math.sqrt(10)];
  }
  function slice(bits, at, mode, x, y) {
    if (mode === 'qpsk') { bits[at] = x > 0 ? 1 : 0; bits[at + 1] = y > 0 ? 1 : 0; return; }
    const level = v => {
      const s = v * Math.sqrt(10);
      const d = s < -2 ? 0 : s < 0 ? 1 : s < 2 ? 3 : 2;
      return d;
    };
    const i = level(x), q = level(y);
    bits[at] = (i >> 1) & 1; bits[at + 1] = i & 1; bits[at + 2] = (q >> 1) & 1; bits[at + 3] = q & 1;
  }

  /* Modulate one symbol's bits (or the fixed preamble pattern when
   * bits is null) into out at sample offset `at`. Peak-normalised to
   * 0.5; pilots scale with the symbol, so equalisation absorbs it. */
  function modulate(p, bits, out, at) {
    const re = new Float64Array(p.n), im = new Float64Array(p.n);
    const pattern = bits === null ? patternBits(p.bitsPerSymbol) : bits;
    let bitAt = 0;
    for (const bin of p.dataBins) {
      const [x, y] = constellation(pattern, bitAt, p.mode);
      bitAt += p.bits;
      re[bin] = x; im[bin] = y;
      re[p.n - bin] = x; im[p.n - bin] = -y;
    }
    for (const bin of p.pilotBins) {
      re[bin] = 1 / Math.SQRT2; im[bin] = 1 / Math.SQRT2;
      re[p.n - bin] = 1 / Math.SQRT2; im[p.n - bin] = -1 / Math.SQRT2;
    }
    fft(re, im, true);
    let peak = 0;
    for (let i = 0; i < p.n; i++) { const a = Math.abs(re[i]); if (a > peak) peak = a; }
    const gain = peak > 0 ? 0.5 / peak : 0;
    for (let i = 0; i < p.cp; i++) out[at + i] = re[p.n - p.cp + i] * gain;
    for (let i = 0; i < p.n; i++) out[at + p.cp + i] = re[i] * gain;
  }

  function createSession(hash, size, mode) {
    if (!(hash instanceof Uint8Array) || hash.length !== 32 || !validMode(mode) ||
        !Number.isInteger(size) || size < 1 || size > LIMIT_FAST) throw Error('format');
    const count = Math.ceil((size + META_FAST) / CHUNK);
    return {id: hash.slice(0, 8), hash, size, count, mode};
  }

  /* Payload chunk `index` of the session stream: 56 bytes of meta
   * (session id, total size, chunk count, mode, SHA-256) first, then
   * file bytes. fileSlice(offset, length) supplies file bytes; the
   * caller reads them (File.slice in the browser, memory in tests). */
  function chunkPayload(session, index, fileSlice) {
    if (!Number.isInteger(index) || index < 0 || index >= session.count) throw Error('chunk-index');
    const at = index === 0 ? 0 : index * CHUNK - META_FAST;
    const length = Math.min(index === 0 ? CHUNK - META_FAST : CHUNK, session.size - at);
    const bytes = fileSlice(at, length);
    if (!(bytes instanceof Uint8Array) || bytes.length !== length) throw Error('file-read');
    const out = new Uint8Array(CHUNK);
    if (index === 0) {
      out.set(session.id, 0);
      const view = new DataView(out.buffer);
      view.setUint32(8, Math.floor(session.size / 2 ** 32));
      view.setUint32(12, session.size >>> 0);
      view.setUint32(16, session.count);
      out[20] = session.mode === 'qam16' ? 1 : 0;
      out.set(session.hash, 24);
      out.set(bytes, META_FAST);
    } else {
      out.set(bytes, 0);
    }
    return out;
  }

  function buildFrame(session, seq, payload) {
    if (!validMode(session.mode) || !Number.isInteger(seq) || seq < 0 || seq >= session.count) {
      throw Error('frame-index');
    }
    if (!(payload instanceof Uint8Array) || payload.length !== CHUNK) throw Error('frame-payload');
    const frame = new Uint8Array(FRAME);
    frame.set(MAGIC, 0);
    frame.set(session.id, 3);
    const view = new DataView(frame.buffer);
    view.setUint16(11, seq);
    view.setUint16(13, session.count);
    frame[15] = session.mode === 'qam16' ? 1 : 0;
    const coded = new Uint8Array(RS_BLOCKS * RS_TOTAL);
    for (let b = 0; b < RS_BLOCKS; b++) {
      coded.set(rsEncode(payload.subarray(b * RS_DATA, (b + 1) * RS_DATA)), b * RS_TOTAL);
    }
    const interleaved = new Uint8Array(RS_BLOCKS * RS_TOTAL);
    for (let i = 0; i < RS_TOTAL; i++) {
      for (let b = 0; b < RS_BLOCKS; b++) interleaved[i * RS_BLOCKS + b] = coded[b * RS_TOTAL + i];
    }
    frame.set(interleaved, HEADER);
    view.setUint32(FRAME - 4, crc(frame, FRAME - 4));
    return frame;
  }

  function frameBits(frame) {
    const bits = new Uint8Array(FRAME * 8);
    for (let i = 0; i < FRAME; i++) for (let b = 0; b < 8; b++) bits[i * 8 + b] = (frame[i] >>> (7 - b)) & 1;
    return bits;
  }

  /* Honest duration: data frames + preamble + beacon pairs at the
   * encoder's fixed data-symbol interval. Single source of UI estimates. */
  function duration(size, mode, rate = 48000) {
    if (!validMode(mode) || !Number.isInteger(size) || size < 1 || size > LIMIT_FAST) throw Error('size');
    const p = profile(rate, mode);
    const frames = Math.ceil((size + META_FAST) / CHUNK);
    const dataSymbols = frames * p.symbolsPerFrame;
    // Match createEncoder: beacons are scheduled by data symbols, not elapsed time.
    const beacons = Math.floor(dataSymbols / BEACON_EVERY);
    return (PREAMBLE_SYMBOLS + dataSymbols + beacons * BEACON_SYMBOLS) * p.symbolSeconds;
  }

  /* Streaming encoder: one call per payload chunk, emits the preamble
   * once (first frame) and a beacon pair after every 10 s of data.
   * The caller feeds chunks in order (File.slice in the browser). */
  function createEncoder(session, p) {
    if (!validMode(session.mode) || p.mode !== session.mode) throw Error('format');
    const enc = {
      session, p, seq: 0, symbols: 0, nextBeacon: BEACON_EVERY,
      encode(payload) {
        const frame = buildFrame(session, this.seq, payload);
        const bits = frameBits(frame);
        const frameSymbols = p.symbolsPerFrame;
        const extra = this.seq === 0 ? PREAMBLE_SYMBOLS : 0;
        let beacons = 0;
        if (this.seq > 0 && this.symbols + frameSymbols >= this.nextBeacon) {
          beacons = BEACON_SYMBOLS;
          this.nextBeacon += BEACON_EVERY;
        }
        const out = new Float32Array((frameSymbols + extra + beacons) * p.symbol);
        let at = 0;
        for (let s = 0; s < extra; s++) { modulate(p, null, out, at); at += p.symbol; }
        for (let s = 0; s < frameSymbols; s++) {
          const full = new Uint8Array(p.bitsPerSymbol);
          full.set(bits.subarray(s * p.bitsPerSymbol, (s + 1) * p.bitsPerSymbol));
          modulate(p, full, out, at);
          at += p.symbol;
        }
        for (let s = 0; s < beacons; s++) { modulate(p, null, out, at); at += p.symbol; }
        this.symbols += frameSymbols;
        this.seq++;
        return out;
      },
    };
    return enc;
  }

  function parseFrame(frame) {
    if (!(frame instanceof Uint8Array) || frame.length !== FRAME || !magic(frame, MAGIC)) return null;
    if (frame[15] !== 0 && frame[15] !== 1) return null;
    const view = new DataView(frame.buffer, frame.byteOffset, frame.byteLength);
    const seq = view.getUint16(11), count = view.getUint16(13);
    if (count < 1 || count > Math.ceil((LIMIT_FAST + META_FAST) / CHUNK) || seq >= count) return null;
    const interleaved = frame.subarray(HEADER, HEADER + RS_BLOCKS * RS_TOTAL);
    const coded = new Uint8Array(RS_BLOCKS * RS_TOTAL);
    for (let i = 0; i < RS_TOTAL; i++) {
      for (let b = 0; b < RS_BLOCKS; b++) coded[b * RS_TOTAL + i] = interleaved[i * RS_BLOCKS + b];
    }
    const payload = new Uint8Array(CHUNK);
    const fixedCoded = new Uint8Array(RS_BLOCKS * RS_TOTAL);
    for (let b = 0; b < RS_BLOCKS; b++) {
      const fixed = rsDecode(coded.subarray(b * RS_TOTAL, (b + 1) * RS_TOTAL));
      if (!fixed) return null;
      /* rsDecode returns the 223 data bytes; re-encode them to
       * restore the full 255-byte codeword (data + parity) for the
       * CRC check over the corrected frame below. */
      fixedCoded.set(rsEncode(fixed), b * RS_TOTAL);
      payload.set(fixed, b * RS_DATA);
    }
    /* The CRC is verified over the Reed-Solomon-corrected frame:
     * checking it on the raw frame first would reject every frame
     * with a correctable bit error before RS ever runs, which made
     * the RS layer dead code. The header itself is not RS-coded,
     * so a damaged header still fails the CRC, as intended. */
    const fixedFrame = new Uint8Array(FRAME);
    fixedFrame.set(frame.subarray(0, HEADER), 0);
    for (let i = 0; i < RS_TOTAL; i++) {
      for (let b = 0; b < RS_BLOCKS; b++) fixedFrame[HEADER + i * RS_BLOCKS + b] = fixedCoded[b * RS_TOTAL + i];
    }
    fixedFrame.set(frame.subarray(FRAME - 4), FRAME - 4);
    if (view.getUint32(FRAME - 4) !== crc(fixedFrame, FRAME - 4)) return null;
    return {seq, count, key: frame.slice(3, 11), mode: frame[15], payload};
  }

  class Decoder {
    constructor(p, onChunk) {
      this.p = p; this.onChunk = onChunk;
      this.samples = new Float32Array(0);
      this.at = 0; this.offset = 0;
      this.locked = false; this.needBeaconCheck = false;
      this.bits = null; this.bitPos = 0;
    }
    push(chunk) {
      const merged = new Float32Array(this.samples.length + chunk.length);
      merged.set(this.samples);
      merged.set(chunk, this.samples.length);
      this.samples = merged;
      const p = this.p;
      while (true) {
        if (!this.locked) {
          const found = this.search();
          if (found < 0) break;
          this.locked = true;
          this.offset = found + PREAMBLE_SYMBOLS * p.symbol;
          this.bits = new Uint8Array(FRAME * 8);
          this.bitPos = 0;
          continue;
        }
        if (this.needBeaconCheck) {
          if (this.samples.length < this.offset + BEACON_SYMBOLS * p.symbol) break;
          if (this.isBeacon(this.offset)) {
            this.offset = this.refineOffset(this.offset) + BEACON_SYMBOLS * p.symbol;
          }
          this.needBeaconCheck = false;
          continue;
        }
        /* Wait for a full symbol; refineOffset only ever returns a
         * start whose symbol fits, so decodeSymbol cannot run out
         * of samples here. At the very end of a transfer the last
         * symbol ends exactly at the end of the stream and must
         * still decode, so no extra headroom is demanded. */
        if (this.samples.length < this.offset + p.symbol) break;
        const decoded = this.decodeSymbol(this.offset);
        if (!decoded) { this.locked = false; this.at = this.offset; continue; }
        this.offset = this.symbolStart + p.symbol;
        const take = Math.min(decoded.length, FRAME * 8 - this.bitPos);
        this.bits.set(decoded.subarray(0, take), this.bitPos);
        this.bitPos += take;
        if (this.bitPos >= FRAME * 8) {
          this.emitFrame();
          this.bitPos = 0;
          this.needBeaconCheck = true;
        }
      }
      /* Retain one symbol of history for the CP refinement. The
       * retention point must never pass the end of the buffer: when
       * the lock is on a preamble near the end of the current chunk,
       * the next symbol start lies beyond the samples received so
       * far, and discarding up to it would throw away the preamble
       * and corrupt the offset accounting. */
      const retainFrom = Math.max(0, Math.min((this.locked ? this.offset : this.at) - p.symbol, this.samples.length));
      if (retainFrom > 0) {
        this.samples = this.samples.slice(retainFrom);
        this.offset -= retainFrom;
        this.at = Math.max(0, this.at - retainFrom);
      }
    }
    /* Find the preamble: four identical pattern symbols repeat, so the
     * signal correlates with itself delayed by one symbol. A pattern
     * check at the refined offset confirms it is a preamble/beacon. */
    search() {
      const p = this.p;
      while (this.at + 2 * p.symbol <= this.samples.length) {
        const d = this.at;
        let num = 0, e1 = 0, e2 = 0;
        for (let i = 0; i < p.symbol; i++) {
          const a = this.samples[d + i], b = this.samples[d + p.symbol + i];
          num += a * b; e1 += a * a; e2 += b * b;
        }
        const score = num / Math.sqrt(e1 * e2 + 1e-12);
        if (score > 0.7) {
          const start = this.findPreambleStart(d);
          if (start >= 0) return start;
          this.at = d + p.symbol;
        } else {
          this.at += 16;
        }
      }
      return -1;
    }
    /* The repetition score is flat over the whole preamble (identical
     * symbols are periodic), so a symbol boundary is located with the
     * cyclic-prefix correlation, verified against the known pattern,
     * and walked back to the first preamble symbol. Returns -1 when
     * the trigger was not a preamble. */
    findPreambleStart(d) {
      const p = this.p;
      let best = -1, bestScore = 0.5;
      const lo = Math.max(0, d - p.symbol), hi = Math.min(this.samples.length - p.symbol, d + p.symbol);
      for (let dd = lo; dd <= hi; dd++) {
        let num = 0, e1 = 0, e2 = 0;
        for (let i = 0; i < p.cp; i++) {
          const x = this.samples[dd + i], y = this.samples[dd + p.n + i];
          num += x * y; e1 += x * x; e2 += y * y;
        }
        const s = num / Math.sqrt(e1 * e2 + 1e-12);
        if (s > bestScore) { bestScore = s; best = dd; }
      }
      if (best < 0) return -1;
      let cand = -1, candScore = 0.6;
      for (let dd = best - 4; dd <= best + 4; dd++) {
        if (dd < 0 || dd + p.symbol > this.samples.length) continue;
        const s = this.patternScore(dd);
        if (s > candScore) { candScore = s; cand = dd; }
      }
      if (cand < 0) return -1;
      while (cand - p.symbol >= 0 && this.patternScore(cand - p.symbol) > 0.6) cand -= p.symbol;
      return cand;
    }

    patternScore(offset) {
      const p = this.p;
      if (offset < 0 || offset + p.symbol > this.samples.length) return 0;
      const re = new Float64Array(p.n), im = new Float64Array(p.n);
      for (let i = 0; i < p.n; i++) { re[i] = this.samples[offset + p.cp + i]; im[i] = 0; }
      fft(re, im, false);
      const pattern = patternBits(p.bitsPerSymbol);
      const known = [];
      let bitAt = 0;
      for (const bin of p.dataBins) { known.push([bin, ...constellation(pattern, bitAt, p.mode)]); bitAt += p.bits; }
      for (const bin of p.pilotBins) known.push([bin, 1 / Math.SQRT2, 1 / Math.SQRT2]);
      let eKn = 0;
      for (const [, kx, ky] of known) eKn += kx * kx + ky * ky;
      let eRx = 0;
      for (const [bin] of known) eRx += re[bin] * re[bin] + im[bin] * im[bin];
      /* A window off by delta samples adds a linear phase ramp over
       * the bins; try delta -1..1 and keep the best correlation. */
      let best = 0;
      for (let delta = -1; delta <= 1; delta++) {
        let numRe = 0, numIm = 0;
        for (const [bin, kx, ky] of known) {
          const ph = 2 * Math.PI * bin * delta / p.n;
          const c = Math.cos(ph), s = Math.sin(ph);
          const xr = re[bin] * c - im[bin] * s, xi = re[bin] * s + im[bin] * c;
          numRe += xr * kx + xi * ky;
          numIm += xi * kx - xr * ky;
        }
        const score = Math.sqrt(numRe * numRe + numIm * numIm) / Math.sqrt(eRx * eKn + 1e-12);
        if (score > best) best = score;
      }
      return best;
    }
    isBeacon(offset) {
      return this.patternScore(offset) > 0.6 && this.patternScore(offset + this.p.symbol) > 0.6;
    }
    /* Cyclic-prefix correlation: the first cp samples of a symbol are
     * a copy of its last cp samples, so the correlation peaks exactly
     * at the true symbol start. Search +-8 samples around `offset`. */
    refineOffset(offset) {
      const p = this.p;
      let best = 0, bestScore = -Infinity;
      for (let d = -8; d <= 8; d++) {
        const o = offset + d;
        if (o < 0 || o + p.symbol > this.samples.length) continue;
        /* Normalised correlation: the raw sum favours high-energy
         * windows and drifts the argmax away from the true boundary. */
        let num = 0, e1 = 0, e2 = 0;
        for (let i = 0; i < p.cp; i++) {
          const x = this.samples[o + i], y = this.samples[o + p.n + i];
          num += x * y; e1 += x * x; e2 += y * y;
        }
        const s = num / Math.sqrt(e1 * e2 + 1e-12);
        if (s > bestScore) { bestScore = s; best = d; }
      }
      return offset + best;
    }
    interpH(bin, pilotBins, pilotH) {
      let lo = 0;
      while (lo < pilotBins.length - 1 && pilotBins[lo + 1] < bin) lo++;
      if (bin <= pilotBins[0]) return pilotH[0];
      if (bin >= pilotBins[pilotBins.length - 1]) return pilotH[pilotH.length - 1];
      const t = (bin - pilotBins[lo]) / (pilotBins[lo + 1] - pilotBins[lo]);
      return [
        pilotH[lo][0] * (1 - t) + pilotH[lo + 1][0] * t,
        pilotH[lo][1] * (1 - t) + pilotH[lo + 1][1] * t,
      ];
    }
    decodeSymbol(offset) {
      const p = this.p;
      const start = this.refineOffset(offset);
      if (start + p.symbol > this.samples.length) return null;
      this.symbolStart = start;
      /* No separate CFO derotation: the per-symbol pilot
       * equalisation below already removes the common phase (and
       * the timing ramp) per carrier, so a tracker that reads the
       * raw pilot phases would only chase timing jitter as if it
       * were carrier offset. */
      const re = new Float64Array(p.n), im = new Float64Array(p.n);
      for (let i = 0; i < p.n; i++) { re[i] = this.samples[start + p.cp + i]; im[i] = 0; }
      fft(re, im, false);
      const pilotH = [];
      for (const bin of p.pilotBins) {
        const kr = 1 / Math.SQRT2, ki = 1 / Math.SQRT2;
        pilotH.push([re[bin] * kr + im[bin] * ki, im[bin] * kr - re[bin] * ki]);
      }
      const bits = new Uint8Array(p.bitsPerSymbol);
      let bitAt = 0;
      for (const bin of p.dataBins) {
        const [hr, hi] = this.interpH(bin, p.pilotBins, pilotH);
        const denom = hr * hr + hi * hi;
        const xr = denom < 1e-12 ? 0 : (re[bin] * hr + im[bin] * hi) / denom;
        const xi = denom < 1e-12 ? 0 : (im[bin] * hr - re[bin] * hi) / denom;
        slice(bits, bitAt, p.mode, xr, xi);
        bitAt += p.bits;
      }
      return bits;
    }
    emitFrame() {
      const frame = new Uint8Array(FRAME);
      for (let i = 0; i < FRAME; i++) {
        let v = 0;
        for (let b = 0; b < 8; b++) v = (v << 1) | this.bits[i * 8 + b];
        frame[i] = v;
      }
      const parsed = parseFrame(frame);
      if (parsed) this.onChunk(parsed);
    }
  }

  /* Session meta is the first 56 bytes of the payload stream:
   * session id (8), total size uint64 (8), chunk count uint32 (4),
   * mode (1), reserved (3), file SHA-256 (32). */
  function parseMeta(chunk0) {
    if (!(chunk0 instanceof Uint8Array) || chunk0.length < META_FAST) throw Error('format');
    const view = new DataView(chunk0.buffer, chunk0.byteOffset, chunk0.byteLength);
    const size = view.getUint32(8) * 2 ** 32 + view.getUint32(12);
    const count = view.getUint32(16);
    if (size < 1 || size > LIMIT_FAST || count !== Math.ceil((size + META_FAST) / CHUNK)) throw Error('size');
    const id = chunk0.slice(0, 8), hash = chunk0.slice(24, 56);
    if ((chunk0[20] !== 0 && chunk0[20] !== 1) || !same(id, hash.subarray(0, 8))) throw Error('format');
    return {id, size, count, mode: chunk0[20] === 1 ? 'qam16' : 'qpsk', hash};
  }

  /* Both receive paths must bind a frame to the validated session before
   * accepting any bytes or allocating storage. */
  function matchesSession(frame, meta) {
    return !!frame && frame.count === meta.count &&
      Number.isInteger(frame.seq) && frame.seq >= 0 && frame.seq < meta.count &&
      frame.mode === (meta.mode === 'qam16' ? 1 : 0) &&
      frame.key instanceof Uint8Array && same(frame.key, meta.id) &&
      frame.payload instanceof Uint8Array && frame.payload.length === CHUNK;
  }

  /* In-memory assembly for tests and small files. The browser uses a
   * persistent Sink instead, so a 100 MB file never sits in RAM. */
  class FastAssembly {
    constructor() { this.parts = new Map(); this.meta = null; }
    add(frame) {
      if (!this.meta) {
        if (frame?.seq !== 0) return false;
        let candidate;
        try { candidate = parseMeta(frame.payload); } catch { return false; }
        if (!matchesSession(frame, candidate)) return false;
        this.meta = candidate;
      }
      if (!matchesSession(frame, this.meta)) return false;
      if (this.parts.has(frame.seq)) return false;
      this.parts.set(frame.seq, frame.payload);
      return true;
    }
    get received() { return this.parts.size; }
    missing() {
      if (!this.meta) return [];
      const out = [];
      for (let i = 0; i < this.meta.count; i++) if (!this.parts.has(i)) out.push(i);
      return out;
    }
    finish() {
      if (!this.meta || this.parts.size !== this.meta.count) throw Error('incomplete');
      const {size, hash} = this.meta;
      const bytes = new Uint8Array(size);
      const digest = new Sha256();
      for (let i = 0; i < this.meta.count; i++) {
        const chunk = this.parts.get(i);
        const localStart = Math.max(META_FAST, i * CHUNK) - i * CHUNK;
        const localEnd = Math.min((i + 1) * CHUNK, META_FAST + size) - i * CHUNK;
        if (localEnd <= localStart) continue;
        const slice = chunk.subarray(localStart, localEnd);
        bytes.set(slice, Math.max(META_FAST, i * CHUNK) - META_FAST);
        digest.update(slice);
      }
      const type = mediaType(bytes);
      if (!type || !same(digest.digest(), hash)) throw Error('digest');
      return {bytes, mime: type[0], name: type[1]};
    }
  }

  /* SNR probe: known pattern symbols the receiver measures before a
   * transfer. pcm must start at a symbol boundary (the receiver aligns
   * it with the Decoder lock, the test fixture builds it aligned). */
  function probeSamples(p, seconds = 2) {
    const symbols = Math.max(1, Math.round(seconds / p.symbolSeconds));
    const out = new Float32Array(symbols * p.symbol);
    for (let s = 0; s < symbols; s++) modulate(p, null, out, s * p.symbol);
    return out;
  }
  function measureSnr(pcm, p) {
    if (!(pcm instanceof Float32Array)) throw Error('format');
    const symbols = Math.min(16, Math.floor(pcm.length / p.symbol));
    if (symbols < 4 || !pcm.subarray(0, symbols * p.symbol).every(Number.isFinite)) throw Error('format');
    const pattern = patternBits(p.bitsPerSymbol);
    const carriers = [...p.dataBins, ...p.pilotBins];
    const known = [];
    let bitAt = 0;
    for (const bin of p.dataBins) { known.push(constellation(pattern, bitAt, p.mode)); bitAt += p.bits; }
    for (let i = 0; i < p.pilotBins.length; i++) known.push([1 / Math.SQRT2, 1 / Math.SQRT2]);
    const zs = carriers.map(() => []);
    for (let s = 0; s < symbols; s++) {
      const re = new Float64Array(p.n), im = new Float64Array(p.n);
      for (let i = 0; i < p.n; i++) { re[i] = pcm[s * p.symbol + p.cp + i]; im[i] = 0; }
      fft(re, im, false);
      carriers.forEach((bin, ci) => {
        const [kx, ky] = known[ci];
        zs[ci].push([re[bin] * kx + im[bin] * ky, im[bin] * kx - re[bin] * ky]);
      });
    }
    const snrs = [];
    for (const z of zs) {
      let mr = 0, mi = 0;
      for (const [a, b] of z) { mr += a; mi += b; }
      mr /= z.length; mi /= z.length;
      const sig = mr * mr + mi * mi;
      let noise = 0;
      for (const [a, b] of z) noise += (a - mr) ** 2 + (b - mi) ** 2;
      snrs.push(sig / Math.max(noise / z.length, 1e-12));
    }
    snrs.sort((a, b) => a - b);
    const snrDb = 10 * Math.log10(snrs[Math.floor(snrs.length / 2)]);
    // Silence, DC or invalid samples cannot establish a measured SNR.
    if (!Number.isFinite(snrDb)) throw Error('format');
    return {snrDb, recommended: snrDb >= 18 ? 'qam16' : 'qpsk'};
  }

  const api = Object.freeze({LIMIT_FAST, MAGIC, META_FAST, CHUNK, FRAME, profile, duration,
    mediaType, createSession, chunkPayload, buildFrame, parseFrame, createEncoder, Decoder,
    FastAssembly, parseMeta, matchesSession, probeSamples, measureSnr, sha256, Sha256, rsEncode, rsDecode});
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.AcousticMediaFastCodec = api;
})(globalThis);
