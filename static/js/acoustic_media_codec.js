/* Binary, offline acoustic media. Separate wire format from the text/link modem. */
(function (root) {
  'use strict';
  const LIMIT = 16 * 1024, CHUNK = 48, HEADER = 15, WIDTH = 16;
  const FRAME = HEADER + CHUNK + 4, MOD = Math.ceil(FRAME * 8 / WIDTH);
  const META = 34, MAX_PACKETS = Math.ceil((LIMIT + META) / CHUNK);
  const PACKET_SECONDS = 0.11 + (MOD + 1) * (.02 + 1 / 300);
  const START = [0x53, 0x4d, 0x02];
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

  function profile(rate, band) {
    if (!Number.isInteger(rate) || rate < 32000 || rate > 96000 || rate % 50 !== 0 ||
        (band === 'high' && rate < 44100)) throw Error('rate');
    const n = rate / 50, guard = Math.round(rate / 300), hop = n + guard;
    const window = n / 4 | 0, leader = window * 16, gap = window * 2;
    const body = (MOD + 1) * hop, tail = window * 4;
    const low = band === 'high' ? 18500 : 4000, syncHz = band === 'high' ? 17800 : 3000;
    const sync = Float32Array.from({length: window}, (_, i) => Math.cos(2 * Math.PI * syncHz * i / rate));
    const syncQ = Float32Array.from({length: window}, (_, i) => Math.sin(2 * Math.PI * syncHz * i / rate));
    const carriers = Array.from({length: WIDTH}, (_, k) => {
      const w = 2 * Math.PI * (low + 100 * k) / rate;
      return [Float32Array.from({length: n}, (_, i) => Math.cos(w * i)),
              Float32Array.from({length: n}, (_, i) => Math.sin(w * i))];
    });
    return {rate, n, guard, hop, window, leader, gap, body, tail, syncHz, sync, syncQ, carriers,
      packetSamples: leader + gap + body + tail};
  }

  function duration(size, repeat = 1) {
    if (!Number.isInteger(size) || size < 1 || size > LIMIT || (repeat !== 1 && repeat !== 2)) throw Error('size');
    return Math.ceil((size + META) / CHUNK) * repeat * PACKET_SECONDS;
  }

  function sizeForSeconds(seconds, repeat = 1) {
    if (!Number.isFinite(seconds) || seconds < 0 || (repeat !== 1 && repeat !== 2)) throw Error('duration');
    return Math.max(0, Math.min(LIMIT, Math.floor(seconds / (repeat * PACKET_SECONDS)) * CHUNK - META));
  }

  async function frames(bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.length < 1 || bytes.length > LIMIT || !mediaType(bytes)) {
      throw Error('format');
    }
    const hash = new Uint8Array(await root.crypto.subtle.digest('SHA-256', bytes));
    const payload = new Uint8Array(bytes.length + META);
    const view = new DataView(payload.buffer);
    view.setUint16(0, bytes.length);
    payload.set(hash, 2);
    payload.set(bytes, META);
    const count = Math.ceil(payload.length / CHUNK);
    return Array.from({length: count}, (_, i) => {
      const frame = new Uint8Array(FRAME), data = new DataView(frame.buffer);
      frame.set(START); frame.set(hash.subarray(0, 8), 3);
      data.setUint16(11, i); data.setUint16(13, count);
      frame.set(payload.subarray(i * CHUNK, (i + 1) * CHUNK), HEADER);
      data.setUint32(FRAME - 4, crc(frame, FRAME - 4));
      return frame;
    });
  }

  function wave(frame, p) {
    const out = new Float32Array(p.packetSamples);
    for (let i = 0; i < p.leader; i++) {
      const ramp = Math.min(1, (i + 1) / 64, (p.leader - i) / 64);
      out[i] = .18 * ramp * Math.cos(2 * Math.PI * p.syncHz * i / p.rate);
    }
    const init = Array.from({length: WIDTH}, (_, k) => k % 3 ? 1 : -1);
    let at = p.leader + p.gap;
    for (let s = -1; s < MOD; s++) {
      if (s >= 0) for (let k = 0; k < WIDTH; k++) {
        const bit = s * WIDTH + k;
        if ((frame[bit >> 3] >>> (7 - (bit & 7))) & 1) init[k] *= -1;
      }
      for (let i = 0; i < p.n; i++) {
        let v = 0;
        for (let k = 0; k < WIDTH; k++) v += init[k] * p.carriers[k][0][i];
        out[at + p.guard + i] = v * .015;
      }
      out.copyWithin(at, at + p.n, at + p.hop);
      at += p.hop;
    }
    return out;
  }

  function parse(bytes) {
    if (!magic(bytes, START)) return null;
    const data = new DataView(bytes.buffer);
    if (data.getUint32(FRAME - 4) !== crc(bytes, FRAME - 4)) return null;
    const count = data.getUint16(13), index = data.getUint16(11);
    if (count < 1 || count > MAX_PACKETS || index >= count) return null;
    return {count, index, key: bytes.slice(3, 11), payload: bytes.slice(HEADER, HEADER + CHUNK)};
  }

  function demod(input, start, p) {
    const bytes = new Uint8Array(FRAME), a = new Float32Array(WIDTH), b = new Float32Array(WIDTH);
    const diffRe = new Float64Array(WIDTH), diffIm = new Float64Array(WIDTH);
    for (let s = -1; s < MOD; s++) {
      const offset = start + (s + 1) * p.hop + p.guard;
      let real = 0, imag = 0;
      for (let k = 0; k < WIDTH; k++) {
        const [c, q] = p.carriers[k];
        let re = 0, im = 0;
        for (let j = 0; j < p.n; j++) {
          const v = input[offset + j];
          re += v * c[j]; im += v * q[j];
        }
        const dr = a[k] * re + b[k] * im;
        const di = a[k] * im - b[k] * re;
        diffRe[k] = dr; diffIm[k] = di;
        const magnitude = dr * dr + di * di;
        if (magnitude > 1e-12 && s >= 0) {
          real += (dr * dr - di * di) / magnitude;
          imag += (2 * dr * di) / magnitude;
        }
        a[k] = re; b[k] = im;
      }
      if (s >= 0) {
        // Squaring differential BPSK removes data polarity. Estimate and
        // remove common phase drift without changing the over-the-air framing.
        const correction = Math.hypot(real, imag) >= WIDTH / 3 ? Math.atan2(imag, real) / 2 : 0;
        const cos = Math.cos(correction), sin = Math.sin(correction);
        for (let k = 0; k < WIDTH; k++) {
          const bit = s * WIDTH + k;
          if (bit < FRAME * 8 && diffRe[k] * cos + diffIm[k] * sin < 0) bytes[bit >> 3] |= 128 >>> (bit & 7);
        }
      }
      // Cheap header discrimination before processing another 30 symbols.
      if (s === 1 && !magic(bytes, START)) return null;
    }
    return parse(bytes);
  }

  class Decoder {
    constructor(p) {
      this.p = p; this.samples = new Float32Array(); this.at = 0; this.run = 0; this.start = null;
    }
    push(chunk, onPacket) {
      const p = this.p, data = new Float32Array(this.samples.length + chunk.length);
      data.set(this.samples); data.set(chunk, this.samples.length);
      while (true) {
        if (this.start !== null) {
          const margin = 3 * p.window;
          if (data.length < this.start + margin + p.body) break;
          const jump = Math.max(1, Math.floor(p.guard / 2));
          const first = Math.max(0, this.start - margin);
          let frame = null, offset = first;
          for (; offset <= this.start + margin; offset += jump) {
            frame = demod(data, offset, p);
            if (frame) break;
          }
          if (frame) onPacket(frame);
          this.at = frame ? offset + p.body - p.guard : this.start + p.body - margin;
          this.start = null;
        }
        if (this.at + p.window > data.length) break;
        let x = 0, y = 0, e = 0;
        for (let j = 0; j < p.window; j++) {
          const v = data[this.at + j];
          x += p.sync[j] * v; y += p.syncQ[j] * v; e += v * v;
        }
        const isLeader = e > .000003 * p.window && (x*x + y*y) > .23 * e * p.window;
        if (isLeader) this.run++;
        else {
          if (this.run >= 10 && this.run <= 20) this.start = this.at + p.gap;
          this.run = 0;
        }
        this.at += p.window;
      }
      const retain = this.start === null ? this.at : Math.max(0, this.start - 3 * p.window);
      this.samples = data.slice(retain);
      this.at -= retain;
      if (this.start !== null) this.start -= retain;
    }
  }

  class Assembly {
    constructor() { this.parts = new Map(); this.first = null; }
    matches(frame) { return !this.first || (same(frame.key, this.first.key) && frame.count === this.first.count); }
    add(frame) {
      if (!this.matches(frame) || this.parts.has(frame.index)) return false;
      if (!this.first) this.first = frame;
      this.parts.set(frame.index, frame.payload);
      return true;
    }
    async finish() {
      if (!this.first || this.parts.size !== this.first.count) throw Error('incomplete');
      const buf = new Uint8Array(this.first.count * CHUNK);
      for (const [index, bytes] of this.parts) buf.set(bytes, index * CHUNK);
      const size = new DataView(buf.buffer).getUint16(0);
      if (size < 1 || size > LIMIT || Math.ceil((size + META) / CHUNK) !== this.first.count) throw Error('size');
      const bytes = buf.slice(META, META + size), type = mediaType(bytes);
      const digest = new Uint8Array(await root.crypto.subtle.digest('SHA-256', bytes));
      if (!same(digest.subarray(0, 8), this.first.key) || !same(digest, buf.subarray(2, META)) || !type) throw Error('digest');
      return {bytes, mime: type[0], name: type[1]};
    }
  }
  const api = Object.freeze({LIMIT, profile, duration, sizeForSeconds, mediaType, frames, wave, Decoder, Assembly});
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.AcousticMediaCodec = api;
})(globalThis);
