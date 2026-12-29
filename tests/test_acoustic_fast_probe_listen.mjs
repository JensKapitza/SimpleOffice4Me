import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  if (probeListen) probeListen.addEventListener');
const end = source.indexOf('\n  save.addEventListener', start);
assert.ok(start >= 0 && end > start);
const helperStart = source.indexOf('  function openFastAudioContext(');
const helperEnd = source.indexOf('  function failure(', helperStart);
assert.ok(helperStart >= 0 && helperEnd > helperStart);
const audioContextHelper = source.slice(helperStart, helperEnd);
const code = audioContextHelper + '\n' + source.slice(start, end);

function harness({resume, ended = false, noTracks = false, lagError = false} = {}) {
  let click, timerId = 0, onEnded, measuredRecording;
  const timers = new Map(), calls = {inputs: 0, stops: 0, closes: 0};
  const status = {textContent: ''}, modeSelect = {value: 'qam16'};
  const track = {readyState: ended ? 'ended' : 'live',
    addEventListener(name, fn) { assert.equal(name, 'ended'); onEnded = fn; },
    removeEventListener(name, fn) { if (name === 'ended' && onEnded === fn) onEnded = undefined; },
    stop() { calls.stops++; }};
  const stream = {getTracks: () => noTracks ? [] : [track]};
  const node = () => ({connect() {}, disconnect() {}, gain: {value: 1}});
  class AudioContext {
    sampleRate = 48000;
    async resume() { await resume; }
    createMediaStreamSource() { calls.inputs++; return node(); }
    createScriptProcessor() { return node(); }
    createGain() { return node(); }
    async close() { calls.closes++; }
  }
  const context = {active: null, preparing: false, status, modeSelect, contextType: AudioContext,
    probeListen: {disabled: false, addEventListener(_name, fn) { click = fn; }},
    navigator: {mediaDevices: {async getUserMedia() { return stream; }}},
    fast: {profile: rate => ({rate, symbol: 2}), probeSamples: () => new Float32Array(2)},
    isFast: () => true, supported: () => true, msg: (_de, en) => en, findProbeLag: recording => {
      if (lagError) throw Error('correlation failed');
      measuredRecording = recording; return -1;
    },
    setTimeout(fn) { timers.set(++timerId, fn); return timerId; },
    clearTimeout(id) { timers.delete(id); },
    begin() { const op = {}; context.active = op; return op; },
    failure(op) { finish(op, 'Failed.'); }, finish, update() {}};
  function finish(op, result) {
    if (context.active !== op) return;
    context.active = null;
    timers.delete(op.deadline);
    if (op.processor) op.processor.onaudioprocess = null;
    op.stream?.getTracks().forEach(t => {
      if (op.trackEnded) t.removeEventListener('ended', op.trackEnded);
      t.stop();
    });
    op.ctx?.close();
    status.textContent = result;
  }
  vm.runInNewContext(code, context);
  return {click: () => click(), stop: () => finish(context.active, 'Stopped.'), calls, status,
    busy: () => Boolean(context.active), timers, modeSelect,
    audioCallback: () => context.active.processor.onaudioprocess,
    recording: () => measuredRecording,
    loseTrack() { track.readyState = 'ended'; onEnded?.(); }, hasListener: () => Boolean(onEnded)};
}

test('stop while the probe context resumes cannot create delayed audio nodes or a timer', async () => {
  let resolve;
  const h = harness({resume: new Promise(r => { resolve = r; })});
  const pending = h.click();
  await new Promise(resolve => setImmediate(resolve));
  h.stop();
  resolve();
  await pending;
  assert.equal(h.calls.inputs, 0);
  assert.equal(h.calls.stops, 1);
  assert.equal(h.calls.closes, 1);
  assert.equal(h.timers.size, 0);
  assert.equal(h.status.textContent, 'Stopped.');
});

test('already ended microphone is not presented as listening', async () => {
  const h = harness({ended: true});
  await h.click();
  assert.equal(h.busy(), false);
  assert.equal(h.calls.inputs, 0);
  assert.equal(h.calls.closes, 1);
  assert.equal(h.hasListener(), false);
  assert.match(h.status.textContent, /Microphone disconnected/);
});

test('empty microphone stream is rejected', async () => {
  const h = harness({noTracks: true});
  await h.click();
  assert.equal(h.busy(), false);
  assert.equal(h.calls.inputs, 0);
  assert.equal(h.timers.size, 0);
});

test('microphone loss during probe cancels measurement without changing the selected mode', async () => {
  const h = harness();
  await h.click();
  assert.equal(h.busy(), true);
  const lateTimer = [...h.timers.values()][0];
  h.loseTrack();
  lateTimer();
  assert.equal(h.busy(), false);
  assert.equal(h.timers.size, 0);
  assert.equal(h.hasListener(), false);
  assert.equal(h.modeSelect.value, 'qam16');
  assert.match(h.status.textContent, /Microphone disconnected/);
});

test('normal no-signal measurement completes and releases microphone', async () => {
  const h = harness();
  await h.click();
  assert.equal(h.calls.inputs, 1);
  [...h.timers.values()][0]();
  assert.equal(h.busy(), false);
  assert.equal(h.modeSelect.value, 'qpsk');
  assert.equal(h.calls.stops, 1);
  assert.equal(h.hasListener(), false);
});

test('probe ends at six seconds of samples even when its timer is delayed', async () => {
  const h = harness();
  await h.click();
  const callback = h.audioCallback(), lateTimer = [...h.timers.values()][0];
  for (let i = 0; i < 141; i++) {
    const samples = new Float32Array(2048).fill(i + 1);
    callback({inputBuffer: {getChannelData: () => samples}});
  }
  assert.equal(h.busy(), false);
  assert.equal(h.timers.size, 0);
  assert.equal(h.recording().length, 48000 * 6);
  assert.equal(h.recording()[0], 1);
  assert.equal(h.recording().at(-1), 141);
  callback({inputBuffer: {getChannelData: () => { throw Error('late sample read'); }}});
  lateTimer();
  assert.equal(h.calls.stops, 1);
});

test('probe timer measures only captured samples, without padding or aliased input', async () => {
  const h = harness();
  await h.click();
  const samples = new Float32Array([1, 2, 3]);
  h.audioCallback()({inputBuffer: {getChannelData: () => samples}});
  samples.fill(9);
  [...h.timers.values()][0]();
  assert.deepEqual(Array.from(h.recording()), [1, 2, 3]);
  assert.equal(h.calls.stops, 1);
});

function assertInvalidProbe(h) {
  assert.equal(h.busy(), false);
  assert.equal(h.timers.size, 0);
  assert.equal(h.calls.stops, 1);
  assert.equal(h.calls.closes, 1);
  assert.equal(h.hasListener(), false);
  assert.equal(h.modeSelect.value, 'qpsk');
  assert.match(h.status.textContent, /Probe signal invalid/);
}

test('probe sample access failure immediately releases audio and selects QPSK', async () => {
  const h = harness();
  await h.click();
  const callback = h.audioCallback(), lateTimer = [...h.timers.values()][0];
  callback({inputBuffer: {getChannelData() { throw Error('channel unavailable'); }}});
  assertInvalidProbe(h);
  lateTimer();
  callback({inputBuffer: {getChannelData() { throw Error('late read'); }}});
  assertInvalidProbe(h);
});

test('probe correlation failure on the timer releases audio and selects QPSK', async () => {
  const h = harness({lagError: true});
  await h.click();
  [...h.timers.values()][0]();
  assertInvalidProbe(h);
});

test('probe correlation failure at the capture limit releases audio exactly once', async () => {
  const h = harness({lagError: true});
  await h.click();
  const callback = h.audioCallback(), lateTimer = [...h.timers.values()][0];
  const samples = new Float32Array(2048);
  for (let i = 0; i < 141; i++) callback({inputBuffer: {getChannelData: () => samples}});
  assertInvalidProbe(h);
  lateTimer();
  assertInvalidProbe(h);
});
