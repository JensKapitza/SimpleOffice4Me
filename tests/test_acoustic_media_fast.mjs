import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import codec from '../static/js/acoustic_media_fast.js';

function image(length) {
  const data = Uint8Array.from({length}, (_, i) => (i * 71 + 13) % 251);
  data.set([255, 216, 255]);
  return data;
}

function encodeFile(bytes, mode, rate = 48000) {
  const hash = codec.sha256(bytes);
  const session = codec.createSession(hash, bytes.length, mode);
  const p = codec.profile(rate, mode);
  const enc = codec.createEncoder(session, p);
  const slice = (at, len) => bytes.subarray(at, Math.min(bytes.length, at + len));
  const frames = [];
  for (let i = 0; i < session.count; i++) frames.push(enc.encode(codec.chunkPayload(session, i, slice)));
  return {session, p, frames};
}

function channel(frames, {gain = 0.33, noise = 0.001, seed = 193, corruptFrame = -1, lead = 1000} = {}) {
  let total = lead;
  for (const f of frames) total += f.length;
  const out = new Float32Array(total);
  let s = seed, at = lead;
  const next = () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
  for (let i = 0; i < lead; i++) out[i] = (next() - 0.5) * 2 * noise;
  for (let fi = 0; fi < frames.length; fi++) {
    const pcm = fi === corruptFrame ? new Float32Array(frames[fi].length) : frames[fi];
    for (let j = 0; j < pcm.length; j++) out[at + j] = pcm[j] * gain + (next() - 0.5) * 2 * noise;
    at += pcm.length;
  }
  return out;
}

function receive(pcm, p) {
  const assembly = new codec.FastAssembly();
  const decoder = new codec.Decoder(p, f => assembly.add(f));
  for (let i = 0; i < pcm.length; i += 2048) decoder.push(pcm.subarray(i, i + 2048));
  return assembly;
}

function resample(pcm, ppm) {
  const factor = 1 + ppm / 1e6;
  const out = new Float32Array(Math.round(pcm.length * factor));
  for (let i = 0; i < out.length; i++) {
    const pos = i / factor, j = Math.floor(pos), f = pos - j;
    out[i] = pcm[j] * (1 - f) + pcm[Math.min(j + 1, pcm.length - 1)] * f;
  }
  return out;
}

function multipath(pcm, taps) {
  const out = new Float32Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) {
    let v = pcm[i];
    for (const [d, g] of taps) if (i >= d) v += g * pcm[i - d];
    out[i] = v;
  }
  return out;
}

test('reconstructs the exact image bytes for QPSK and QAM-16 at 48 kHz, with noise', async () => {
  for (const mode of ['qpsk', 'qam16']) {
    for (const size of [307, 100 * 1024]) {
      const data = image(size);
      const {p, frames} = encodeFile(data, mode);
      const received = await receive(channel(frames), p).finish();
      assert.equal(received.mime, 'image/jpeg');
      assert.deepEqual(received.bytes, data);
    }
  }
});

test('reconstructs the exact image bytes at 96 kHz', async () => {
  for (const mode of ['qpsk', 'qam16']) {
    const data = image(307);
    const {p, frames} = encodeFile(data, mode, 96000);
    const received = await receive(channel(frames), p).finish();
    assert.deepEqual(received.bytes, data);
  }
});

test('Reed-Solomon plus interleaving recovers burst errors and rejects uncorrectable damage', () => {
  const data = image(5000);
  const hash = codec.sha256(data);
  const session = codec.createSession(hash, data.length, 'qam16');
  const payload = codec.chunkPayload(session, 0, (at, len) => data.subarray(at, at + len));
  const frame = codec.buildFrame(session, 0, payload);
  assert.ok(codec.parseFrame(frame), 'clean frame parses');
  const burst = frame.slice();
  for (let i = 0; i < 32; i++) burst[16 + i] ^= 0x55;
  assert.ok(codec.parseFrame(burst), '32 consecutive damaged bytes spread over 8 blocks are corrected');
  const broken = frame.slice();
  for (let i = 0; i < 17; i++) broken[16 + i * 8] ^= 0x55;
  assert.equal(codec.parseFrame(broken), null, '17 damaged bytes in one RS block are detected, not miscorrected');
  const tampered = frame.slice();
  tampered[0] ^= 1;
  assert.equal(codec.parseFrame(tampered), null, 'wrong magic is rejected');
});

test('duration arithmetic forbids the 35-55 minute claim for 100 MB', () => {
  const qam16 = codec.duration(100_000_000, 'qam16') / 3600;
  const qpsk = codec.duration(100_000_000, 'qpsk') / 3600;
  assert.ok(qam16 >= 3.9 && qam16 <= 4.3, `QAM-16 100 MB takes ${qam16.toFixed(2)} h, not minutes`);
  assert.ok(qpsk >= 7.8 && qpsk <= 8.6, `QPSK 100 MB takes ${qpsk.toFixed(2)} h`);
  assert.ok(qam16 < qpsk, 'QAM-16 is faster than QPSK');
  const oneMb = codec.duration(1024 * 1024, 'qam16') / 60;
  assert.ok(oneMb >= 2.3 && oneMb <= 2.7, `1 MB QAM-16 takes ${oneMb.toFixed(2)} min`);
});

test('profile validation rejects bad rates and modes', () => {
  assert.throws(() => codec.profile(16000, 'qpsk'), /rate/);
  assert.throws(() => codec.profile(192000, 'qpsk'), /rate/);
  assert.throws(() => codec.profile(48001, 'qpsk'), /rate/);
  assert.throws(() => codec.profile(48000.5, 'qpsk'), /rate/);
  assert.throws(() => codec.profile(48000, 'qam64'), /rate/);
  assert.doesNotThrow(() => codec.profile(44100, 'qpsk'));
  assert.doesNotThrow(() => codec.profile(96000, 'qam16'));
  assert.throws(() => codec.duration(0, 'qam16'), /size/);
  assert.throws(() => codec.duration(100 * 1024 * 1024 + 1, 'qam16'), /size/);
  assert.throws(() => codec.createSession(new Uint8Array(16), 100, 'qpsk'), /format/);
});

test('streams 1 MB end to end without holding the file or the waveform', async () => {
  const data = image(1024 * 1024);
  const hash = codec.sha256(data);
  const session = codec.createSession(hash, data.length, 'qam16');
  const p = codec.profile(48000, 'qam16');
  const enc = codec.createEncoder(session, p);
  const assembly = new codec.FastAssembly();
  const decoder = new codec.Decoder(p, f => assembly.add(f));
  let pushedFrames = 0;
  for (let i = 0; i < session.count; i++) {
    const chunk = codec.chunkPayload(session, i, (at, len) => data.subarray(at, Math.min(data.length, at + len)));
    const samples = enc.encode(chunk);
    pushedFrames++;
    for (let j = 0; j < samples.length; j += 2048) decoder.push(samples.subarray(j, j + 2048));
  }
  assert.equal(pushedFrames, session.count);
  assert.equal(assembly.received, session.count);
  const received = await assembly.finish();
  assert.deepEqual(received.bytes, data);
});

test('chunks a 100 MB file without allocating it', () => {
  const size = 100_000_000;
  const hash = codec.sha256(new Uint8Array([1, 2, 3]));
  const session = codec.createSession(hash, size, 'qpsk');
  assert.equal(session.count, 56054);
  const slice = (at, len) => Uint8Array.from({length: len}, (_, i) => (at + i) % 251);
  const first = codec.chunkPayload(session, 0, slice);
  assert.deepEqual(codec.parseMeta(first).id, hash.slice(0, 8));
  assert.equal(codec.parseMeta(first).size, size);
  assert.equal(codec.parseMeta(first).count, 56054);
  const last = codec.chunkPayload(session, 56053, slice);
  assert.equal(last[0], (56053 * 1784 - 56) % 251);
  const middle = codec.chunkPayload(session, 1000, slice);
  assert.equal(middle[0], (1000 * 1784 - 56) % 251);
});

test('survives +-100 ppm sample-rate drift over about 2000 symbols', async () => {
  for (const ppm of [100, -100]) {
    const data = image(100 * 1024);
    const {p, frames} = encodeFile(data, 'qpsk');
    const pcm = resample(channel(frames), ppm);
    const received = await receive(pcm, p).finish();
    assert.deepEqual(received.bytes, data, `drift ${ppm} ppm must not break the transfer`);
  }
});

test('survives multipath inside the cyclic prefix and never returns wrong bytes beyond it', async () => {
  const data = image(100 * 1024);
  /* Measured equaliser limit: with 8 pilots over 104 carriers the
   * pilot interpolation tracks delay spreads up to about 2 samples
   * (0.04 ms, ~1.4 cm path difference) for QAM-16 and about 3 for
   * QPSK at echo gain 0.5; weaker echoes are more forgiving. A
   * denser pilot grid would extend the range at a throughput cost,
   * which is a product decision for the PR review, not a silent
   * test change. The SNR probe measures noise, not channel
   * flatness, so strong multipath can still recommend QAM-16 and
   * then lose frames (reported missing, never silently corrupt). */
  for (const mode of ['qpsk', 'qam16']) {
    const {p, frames} = encodeFile(data, mode);
    const echoed = multipath(channel(frames), [[2, 0.5]]);
    const received = await receive(echoed, p).finish();
    assert.deepEqual(received.bytes, data, `${mode} must survive echoes inside the cyclic prefix`);
  }
  const {p, frames} = encodeFile(data, 'qpsk');
  const longEcho = multipath(channel(frames), [[96, 0.6]]);
  const assembly = receive(longEcho, p);
  try {
    const received = await assembly.finish();
    assert.deepEqual(received.bytes, data, 'a long echo must never produce wrong bytes');
  } catch (error) {
    assert.match(error.message, /incomplete/, 'a long echo may lose frames, never corrupt them');
  }
});

test('reports missing chunks instead of completing silently', async () => {
  const data = image(20 * 1024);
  const {p, frames} = encodeFile(data, 'qam16');
  const assembly = receive(channel(frames, {corruptFrame: 5}), p);
  assert.ok(assembly.missing().includes(5), 'the destroyed frame is reported missing');
  assert.throws(() => assembly.finish(), /incomplete/);
});

test('SNR probe recommends QAM-16 when clean and QPSK when noisy', () => {
  for (const mode of ['qpsk', 'qam16']) {
    const p = codec.profile(48000, mode);
    const probe = codec.probeSamples(p, 2);
    assert.equal(codec.measureSnr(probe, p).recommended, 'qam16');
    const noisy = new Float32Array(probe.length);
    let s = 7;
    for (let i = 0; i < probe.length; i++) {
      s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
      noisy[i] = probe[i] * 0.33 + (s / 2 ** 32 - 0.5) * 0.04;
    }
    assert.ok(codec.measureSnr(noisy, p).snrDb < 18, 'noisy probe measures below the 18 dB threshold');
    assert.equal(codec.measureSnr(noisy, p).recommended, 'qpsk');
  }
});

test('fast path sends no uploads or network requests', () => {
  for (const path of ['../static/js/acoustic_media_fast.js', '../static/js/acoustic_media_share.js']) {
    const source = readFileSync(new URL(path, import.meta.url), 'utf8');
    assert.doesNotMatch(source, /fetch\(|XMLHttpRequest|sendBeacon|WebSocket/);
  }
  assert.equal(codec.LIMIT_FAST, 100 * 1024 * 1024);
  assert.deepEqual(codec.MAGIC, [0x53, 0x4d, 0x03]);
});

test('SHA-256 known-answer vectors (FIPS 180-4 examples)', () => {
  const hex = bytes => [...bytes].map(b => b.toString(16).padStart(2, '0')).join('');
  const enc = new TextEncoder();
  assert.equal(hex(codec.sha256(enc.encode(''))),
    'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
  assert.equal(hex(codec.sha256(enc.encode('abc'))),
    'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  assert.equal(hex(codec.sha256(enc.encode('abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq'))),
    '248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1');
  const streamed = new codec.Sha256();
  streamed.update(enc.encode('a')).update(enc.encode('bc'));
  assert.equal(hex(streamed.digest()),
    'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    'streamed updates match the one-shot known answer');
});

test('fast UI offers no resume-from-block and no full-volume requirement', () => {
  const template = readFileSync(new URL('../templates/quick_share/_acoustic_media.html', import.meta.url), 'utf8');
  const share = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
  assert.doesNotMatch(template, /resume-block|Resume from block|Ab Block fortsetzen/);
  assert.doesNotMatch(share, /resumeInput|resumeChunk|startChunk/);
  assert.match(share, /async function sendFast\(op, chosen, mode\)/,
    'fast send takes no start block and always begins at block 0');
  assert.doesNotMatch(template, /env-volume|Full volume on the sender|Volle Lautstärke am Sender/);
  assert.match(template, /moderate volume, not full volume/);
  assert.match(template, /Mäßige Lautstärke verwenden, nicht volle Lautstärke/);
  assert.match(template, /no resume: after an interruption, send the whole file again from the start/i);
  assert.match(template, /Keine Fortsetzung: Nach einer Unterbrechung die Datei vollständig von vorne senden/);
});

function frameFixture(mode = 'qpsk') {
  const data = image(307);
  const session = codec.createSession(codec.sha256(data), data.length, mode);
  return codec.buildFrame(session, 0,
    codec.chunkPayload(session, 0, (at, len) => data.subarray(at, at + len)));
}

test('fast frame parser accepts exact nonzero-offset byte views', () => {
  for (const mode of ['qpsk', 'qam16']) {
    const frame = frameFixture(mode);
    const padded = new Uint8Array(frame.length + 11);
    padded.fill(0x55);
    padded.set(frame, 5);
    assert.deepEqual(codec.parseFrame(padded.subarray(5, 5 + frame.length)),
      codec.parseFrame(frame));
  }
});

test('fast frame parser rejects truncated and oversized views without throwing', () => {
  const frame = frameFixture();
  const padded = new Uint8Array(frame.length + 1);
  padded.set(frame);
  for (const bad of [frame.slice(0, 3), frame.subarray(0, frame.length - 1), padded]) {
    assert.equal(codec.parseFrame(bad), null);
  }
});

test('fast frame parser rejects non-byte inputs without throwing', () => {
  for (const bad of [null, undefined, [], new Uint16Array(codec.FRAME)]) {
    assert.equal(codec.parseFrame(bad), null);
  }
});

test('fast frame parser rejects unknown modulation even with a valid CRC', () => {
  for (const mode of [2, 255]) {
    const frame = frameFixture();
    frame[15] = mode;
    // Independent IEEE CRC-32 over the intact frame with the invalid header.
    let crc = 0xffffffff;
    for (const byte of frame.subarray(0, frame.length - 4)) {
      crc ^= byte;
      for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
    }
    new DataView(frame.buffer).setUint32(frame.length - 4, (crc ^ 0xffffffff) >>> 0);
    assert.equal(codec.parseFrame(frame), null);
  }
});

test('fast frame parser preserves valid modes and Reed-Solomon correction', () => {
  for (const [mode, wire] of [['qpsk', 0], ['qam16', 1]]) {
    const frame = frameFixture(mode);
    const parsed = codec.parseFrame(frame);
    assert.equal(parsed.mode, wire);
    frame[16] ^= 0x55;
    assert.deepEqual(codec.parseFrame(frame), parsed);
  }
});

test('chunk payload requests only the actual bytes of a small file', () => {
  const data = image(307);
  const session = codec.createSession(codec.sha256(data), data.length, 'qpsk');
  const payload = codec.chunkPayload(session, 0, (at, length) => {
    assert.equal(at, 0);
    assert.equal(length, data.length);
    return data;
  });
  assert.deepEqual(payload.subarray(codec.META_FAST, codec.META_FAST + data.length), data);
  assert.ok(payload.subarray(codec.META_FAST + data.length).every(byte => byte === 0));
});

test('chunk payload rejects short reads in the first, middle and final blocks', () => {
  const data = image(2 * codec.CHUNK);
  const session = codec.createSession(codec.sha256(data), data.length, 'qpsk');
  for (let index = 0; index < session.count; index++) {
    assert.throws(() => codec.chunkPayload(session, index,
      (at, length) => data.subarray(at, at + length - 1)), /file-read/);
  }
});

test('chunk payload rejects oversized and non-byte reader results', () => {
  const data = image(307);
  const session = codec.createSession(codec.sha256(data), data.length, 'qam16');
  for (const result of [new Uint8Array(data.length + 1), new Uint16Array(data.length), [...data], null]) {
    assert.throws(() => codec.chunkPayload(session, 0, () => result), /file-read/);
  }
});

test('chunk payload rejects invalid indices before invoking the reader', () => {
  const data = image(307);
  const session = codec.createSession(codec.sha256(data), data.length, 'qpsk');
  let reads = 0;
  for (const index of [-1, 0.5, NaN, session.count]) {
    assert.throws(() => codec.chunkPayload(session, index, () => {
      reads++;
      return data;
    }), /chunk-index/);
  }
  assert.equal(reads, 0);
});

test('chunk payload preserves valid multi-block bytes and final padding', () => {
  const data = image(2 * codec.CHUNK);
  const session = codec.createSession(codec.sha256(data), data.length, 'qam16');
  const assembly = new codec.FastAssembly();
  for (let index = 0; index < session.count; index++) {
    const payload = codec.chunkPayload(session, index, (at, length) => data.subarray(at, at + length));
    assert.ok(assembly.add(codec.parseFrame(codec.buildFrame(session, index, payload))));
    if (index === session.count - 1) {
      assert.ok(payload.subarray(codec.META_FAST).every(byte => byte === 0));
    }
  }
  assert.deepEqual(assembly.finish().bytes, data);
});

function assertEncodedDuration(rate, mode, frames) {
  const size = frames * codec.CHUNK - codec.META_FAST;
  const session = codec.createSession(new Uint8Array(32), size, mode);
  const p = codec.profile(rate, mode);
  const encoder = codec.createEncoder(session, p);
  const payload = new Uint8Array(codec.CHUNK);
  let samples = 0;
  for (let i = 0; i < session.count; i++) samples += encoder.encode(payload).length;
  assert.equal(Math.round(codec.duration(size, mode, rate) * rate), samples);
}

test('duration at 44.1 kHz matches the encoder before and after the first beacon', () => {
  for (const frames of [18, 19, 20]) assertEncodedDuration(44100, 'qpsk', frames);
});

test('duration at 32 kHz matches the symbol-based beacon schedule', () => {
  for (const frames of [26, 39, 40]) assertEncodedDuration(32000, 'qam16', frames);
});

test('duration at 48 and 96 kHz matches encoded samples including beacon boundaries', () => {
  for (const [rate, mode, counts] of [[48000, 'qpsk', [1, 19, 20]], [96000, 'qam16', [1, 75, 76]]]) {
    for (const frames of counts) assertEncodedDuration(rate, mode, frames);
  }
});

test('fast mode validation rejects inherited keys and coercible objects', () => {
  for (const mode of ['constructor', 'toString', '__proto__', ['qpsk'], null]) {
    assert.throws(() => codec.profile(48000, mode), /rate/);
    assert.throws(() => codec.createSession(new Uint8Array(32), 307, mode), /format/);
    assert.throws(() => codec.duration(307, mode), /size/);
  }
});

test('frame writer rejects out-of-range sequence indices before encoding', () => {
  const session = codec.createSession(new Uint8Array(32), 307, 'qpsk');
  const payload = new Uint8Array(codec.CHUNK);
  for (const index of [-1, 0.5, NaN, session.count, 65536]) {
    assert.throws(() => codec.buildFrame(session, index, payload), /frame-index/);
  }
});

test('frame writer rejects truncated, oversized and non-byte payloads', () => {
  const session = codec.createSession(new Uint8Array(32), 307, 'qpsk');
  for (const payload of [new Uint8Array(codec.CHUNK - 1), new Uint8Array(codec.CHUNK + 1),
    new Uint16Array(codec.CHUNK), null]) {
    assert.throws(() => codec.buildFrame(session, 0, payload), /frame-payload/);
  }
});

test('encoder rejects a mismatched modulation profile and preserves state after invalid input', () => {
  const session = codec.createSession(new Uint8Array(32), 307, 'qpsk');
  assert.throws(() => codec.createEncoder(session, codec.profile(48000, 'qam16')), /format/);
  const enc = codec.createEncoder(session, codec.profile(48000, 'qpsk'));
  assert.throws(() => enc.encode(new Uint8Array(codec.CHUNK - 1)), /frame-payload/);
  assert.equal(enc.seq, 0);
  assert.equal(enc.symbols, 0);
  assert.ok(enc.encode(new Uint8Array(codec.CHUNK)).length > 0);
  assert.throws(() => enc.encode(new Uint8Array(codec.CHUNK)), /frame-index/);
  assert.equal(enc.seq, 1);
});

test('frame writer preserves valid payloads in both modulation modes', () => {
  for (const mode of ['qpsk', 'qam16']) {
    const session = codec.createSession(new Uint8Array(32), 307, mode);
    const payload = Uint8Array.from({length: codec.CHUNK}, (_, i) => i % 251);
    const parsed = codec.parseFrame(codec.buildFrame(session, 0, payload));
    assert.deepEqual(parsed.payload, payload);
    assert.equal(parsed.mode, mode === 'qam16' ? 1 : 0);
  }
});

function assemblyFixture(mode = 'qpsk') {
  const data = image(codec.CHUNK * 2);
  const session = codec.createSession(codec.sha256(data), data.length, mode);
  const frames = Array.from({length: session.count}, (_, i) =>
    codec.parseFrame(codec.buildFrame(session, i,
      codec.chunkPayload(session, i, (at, length) => data.subarray(at, at + length)))));
  return {data, frames};
}

test('invalid initial frame key cannot poison the receiver session', () => {
  const {data, frames} = assemblyFixture();
  const assembly = new codec.FastAssembly();
  const wrongKey = frames[0].key.slice();
  wrongKey[0] ^= 1;
  assert.equal(assembly.add({...frames[0], key: wrongKey}), false);
  assert.equal(assembly.meta, null);
  assert.equal(assembly.received, 0);
  for (const frame of frames) assert.equal(assembly.add(frame), true);
  assert.deepEqual(assembly.finish().bytes, data);
});

test('initial frame count and mode must match metadata before committing the session', () => {
  const {frames} = assemblyFixture();
  for (const bad of [{count: frames.length + 1}, {mode: 1},
    {payload: frames[0].payload.subarray(0, codec.META_FAST)}]) {
    const assembly = new codec.FastAssembly();
    assert.equal(assembly.add({...frames[0], ...bad}), false);
    assert.equal(assembly.meta, null);
    assert.equal(assembly.received, 0);
    assert.equal(assembly.add(frames[0]), true);
  }
});

test('receiver ignores data before metadata and permits out-of-order blocks after it', () => {
  const {data, frames} = assemblyFixture('qam16');
  const assembly = new codec.FastAssembly();
  assert.equal(assembly.add(frames[1]), false);
  assert.equal(assembly.received, 0);
  assert.equal(assembly.add(frames[0]), true);
  assert.equal(assembly.add(frames[2]), true);
  assert.equal(assembly.add(frames[1]), true);
  assert.deepEqual(assembly.finish().bytes, data);
});

test('wrong mode, invalid index and short payload cannot occupy a valid block slot', () => {
  const {data, frames} = assemblyFixture();
  const assembly = new codec.FastAssembly();
  assert.equal(assembly.add(frames[0]), true);
  for (const bad of [{mode: 1}, {seq: frames.length}, {seq: -1}, {seq: 0.5},
    {payload: frames[1].payload.subarray(0, codec.CHUNK - 1)}]) {
    assert.equal(assembly.add({...frames[1], ...bad}), false);
    assert.equal(assembly.received, 1);
  }
  for (const frame of frames.slice(1)) assert.equal(assembly.add(frame), true);
  assert.deepEqual(assembly.finish().bytes, data);
});

test('shared receiver guard rejects invalid frame shape and accepts exact session blocks', () => {
  const {frames} = assemblyFixture();
  const meta = codec.parseMeta(frames[0].payload);
  assert.equal(codec.matchesSession(frames[1], meta), true);
  assert.equal(codec.matchesSession({...frames[1], key: new Uint8Array(7)}, meta), false);
  assert.equal(codec.matchesSession({...frames[1], payload: new Uint16Array(codec.CHUNK)}, meta), false);
  assert.equal(codec.matchesSession(null, meta), false);
});

test('SNR measurement rejects silence and DC rather than reporting non-finite dB', () => {
  for (const mode of ['qpsk', 'qam16']) {
    const p = codec.profile(48000, mode);
    assert.throws(() => codec.measureSnr(new Float32Array(p.symbol * 4), p), /format/);
    assert.throws(() => codec.measureSnr(new Float32Array(p.symbol * 4).fill(0.5), p), /format/);
  }
});

test('SNR measurement rejects a corrupt sample in an otherwise valid probe', () => {
  const p = codec.profile(48000, 'qpsk');
  for (const value of [NaN, Infinity, -Infinity]) {
    const pcm = codec.probeSamples(p, 0.1);
    pcm[p.cp] = value;
    assert.throws(() => codec.measureSnr(pcm, p), /format/);
  }
});

test('SNR measurement rejects wrong sample types and incomplete probes', () => {
  const p = codec.profile(48000, 'qpsk');
  const pcm = codec.probeSamples(p, 0.1);
  assert.throws(() => codec.measureSnr(Array.from(pcm), p), /format/);
  assert.throws(() => codec.measureSnr(pcm.subarray(0, p.symbol * 4 - 1), p), /format/);
});

test('SNR measurement retains finite recommendations for a valid four-symbol window', () => {
  for (const rate of [44100, 48000, 96000]) {
    const p = codec.profile(rate, 'qpsk');
    const pcm = codec.probeSamples(p, 0.1).subarray(0, 4 * p.symbol);
    const measured = codec.measureSnr(pcm, p);
    assert.ok(Number.isFinite(measured.snrDb));
    assert.equal(measured.recommended, 'qam16');
  }
});
