import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import codec from '../static/js/acoustic_media_fast.js';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  function findProbeLag(');
const end = source.indexOf('\n  if (probeSend)', start);
assert.ok(start >= 0 && end > start);
const findProbeLag = vm.runInThisContext(source.slice(start, end) + '\nfindProbeLag;');
const profile = codec.profile(48000, 'qpsk');
const template = codec.probeSamples(profile, profile.symbolSeconds);
const pcm = codec.probeSamples(profile, 16 * profile.symbolSeconds);

function checkLock(recording, offset) {
  const lag = findProbeLag(recording, template);
  assert.ok(lag >= offset, `missing probe at sample ${offset}: ${lag}`);
  assert.equal((lag - offset) % profile.symbol, 0);
  assert.equal(codec.measureSnr(recording.subarray(lag, lag + 16 * profile.symbol), profile).recommended, 'qam16');
}

for (let offset = 0; offset < 8; offset++) {
  test(`probe locks at sample phase ${offset}`, () => {
    const recording = new Float32Array(offset + pcm.length);
    recording.set(pcm, offset);
    checkLock(recording, offset);
  });
}
test('probe locks with a non-aligned delay, attenuation and deterministic noise', () => {
  const offset = 1001, recording = new Float32Array(offset + pcm.length);
  let seed = 193;
  for (let i = 0; i < recording.length; i++) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    recording[i] = (seed / 2 ** 32 - .5) * .004 + (i >= offset ? pcm[i - offset] * .4 : 0);
  }
  checkLock(recording, offset);
});

test('a perfect trailing symbol without four complete symbols is not a measurement lock', () => {
  const recording = new Float32Array(10 * profile.symbol);
  recording.set(template, 9 * profile.symbol);
  assert.equal(findProbeLag(recording, template), -1);
});

test('silence cannot lock', () => {
  assert.equal(findProbeLag(new Float32Array(16 * profile.symbol), template), -1);
});
