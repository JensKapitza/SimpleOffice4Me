import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import codec from '../static/js/acoustic_media_codec.js';

function image(length) {
  const data = Uint8Array.from({length}, (_, i) => i * 71 % 251);
  data.set([255, 216, 255]);
  return data;
}

function simulate(profile, frames, assembly) {
  const decoder = new codec.Decoder(profile);
  const a = new Float32Array(371 + frames.length * profile.packetSamples + 1301);
  let seed = 193, offset = 371;
  for (const frame of frames) {
    const pcm = codec.wave(frame, profile);
    for (let j = 0; j < pcm.length; j++) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      a[offset + j] = pcm[j] * .33 + (seed / 2**32 - .5) * .002;
    }
    offset += pcm.length;
  }
  for (let i = 0; i < a.length; i += 2048) decoder.push(a.subarray(i, i + 2048), f => assembly.add(f));
}

test('reconstructs the exact image bytes for both bands and common sample rates', async () => {
  const data = image(307), frames = await codec.frames(data);
  for (const rate of [44100, 48000]) for (const band of ['audible', 'high']) {
    const assembly = new codec.Assembly();
    simulate(codec.profile(rate, band), frames, assembly);
    const received = await assembly.finish();
    assert.equal(received.mime, 'image/jpeg');
    assert.deepEqual(received.bytes, data);
  }
});

test('accepts duplicated and reordered blocks without confusing a different transfer', async () => {
  const bytes = Uint8Array.from([79, 103, 103, 83, ...image(173)]);
  const frames = await codec.frames(bytes), unrelated = await codec.frames(image(270));
  const assembly = new codec.Assembly();
  simulate(codec.profile(48000, 'audible'), [
    frames.at(-1), unrelated[0], frames.at(-1), ...frames.slice(0, -1).reverse(),
  ], assembly);
  const result = await assembly.finish();
  assert.equal(result.mime, 'audio/ogg');
  assert.deepEqual(result.bytes, bytes);
});

test('does not expose missing or tampered data and enforces the explicit size limit', async () => {
  const frames = await codec.frames(image(90)), p = codec.profile(48000, 'high');
  const assembly = new codec.Assembly();
  const corrupt = frames.at(-1).slice();
  corrupt[17] ^= 0x20;
  simulate(p, [...frames.slice(0, -1), corrupt], assembly);
  await assert.rejects(assembly.finish(), /incomplete/);
  await assert.rejects(codec.frames(image(16 * 1024 + 1)), /format/);
  await assert.rejects(codec.frames(new Uint8Array([0, 0, 0])), /format/);
  assert.throws(() => codec.profile(32000, 'high'), /rate/);
});

test('media panel sends no uploads or network requests and APK save remains explicit', () => {
  const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /fetch\(|XMLHttpRequest|sendBeacon|WebSocket/);
  assert.match(source, /save.addEventListener\('click'/);
  assert.match(source, /getUserMedia\(/);
});

test('retains the first transfer when receiving resumes with duplicates and unrelated blocks', async () => {
  const bytes = image(355), frames = await codec.frames(bytes);
  const unrelated = await codec.frames(image(450));
  const p = codec.profile(48000, 'audible'), saved = new codec.Assembly();
  simulate(p, frames.slice(0, 3), saved);
  assert.equal(saved.parts.size, 3);
  assert.equal(saved.matches({key: unrelated[2].slice(3, 11), count: unrelated.length}), false);
  simulate(p, [unrelated[2], frames[1], ...frames.slice(3)], saved);
  assert.deepEqual((await saved.finish()).bytes, bytes);
});

test('near-ultrasound survives sample-rate conversion and small simulated clock differences', async () => {
  const bytes = image(511), frames = await codec.frames(bytes);
  for (const [tx, rx] of [[44100, 48000], [48000, 44100], [48000, 48000]]) {
    for (const ppm of [-200, 200]) {
      const sender = codec.profile(tx, 'high'), receiver = codec.profile(rx, 'high');
      const decoder = new codec.Decoder(receiver), assembly = new codec.Assembly();
      const pcm = new Float32Array(712 + frames.length * sender.packetSamples);
      frames.forEach((f, i) => pcm.set(codec.wave(f, sender), 350 + i * sender.packetSamples));
      const ratio = (tx / rx) * (1 + ppm / 1e6);
      const converted = new Float32Array(Math.floor((pcm.length - 2) / ratio));
      for (let i = 0; i < converted.length; i++) {
        const at = i * ratio, j = Math.floor(at), fraction = at - j;
        converted[i] = (pcm[j] * (1 - fraction) + pcm[j + 1] * fraction) * .4;
      }
      for (let i = 0; i < converted.length; i += 2048) {
        decoder.push(converted.subarray(i, i + 2048), frame => assembly.add(frame));
      }
      assert.equal(assembly.parts.size, frames.length, `${tx} -> ${rx}, ${ppm} ppm`);
      assert.deepEqual((await assembly.finish()).bytes, bytes);
    }
  }
});

test('photo duration presets respect packet boundaries and repetition', () => {
  for (const [seconds, repeat, max] of [[30, 1, 1502], [60, 1, 3038], [30, 2, 734], [60, 2, 1502]]) {
    assert.equal(codec.sizeForSeconds(seconds, repeat), max);
    assert.ok(codec.duration(max, repeat) <= seconds);
    assert.ok(codec.duration(max + 1, repeat) > seconds);
  }
  assert.equal(codec.sizeForSeconds(0), 0);
  assert.equal(codec.sizeForSeconds(99999), codec.LIMIT);
});
