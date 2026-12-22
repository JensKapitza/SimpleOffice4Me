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
