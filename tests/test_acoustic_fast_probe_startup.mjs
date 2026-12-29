import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(process.env.ACOUSTIC_PROBE_SOURCE || new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  if (probeListen) probeListen.addEventListener');
const end = source.indexOf('\n  let nativeSavePending', start);
assert.ok(start >= 0);
const code = source.slice(start, end < 0 ? undefined : end);
const flush = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
}
function fixture() {
  const microphone = deferred(), resume = deferred(), timers = new Map(), status = {};
  const calls = {stops: 0, closes: 0, inputs: 0, listeners: 0};
  let click, serial = 0;
  const track = {readyState: 'live', stop() { calls.stops++; },
    addEventListener() { calls.listeners++; }, removeEventListener() { calls.listeners--; }};
  const stream = {getTracks: () => [track]};
  const node = () => ({connect() {}, gain: {value: 1}});
  const box = {active: null, preparing: false, status, supported: () => true,
    modeSelect: {value: 'qam16'}, probeListen: {addEventListener(_event, fn) { click = fn; }},
    navigator: {mediaDevices: {getUserMedia: () => microphone.promise}},
    begin() { return box.active = {}; }, msg: (_de, en) => en,
    openFastAudioContext(op) { op.ctx = {sampleRate: 48000, resume: () => resume.promise,
      createMediaStreamSource() { calls.inputs++; return node(); },
      createScriptProcessor: node, createGain: node}; },
    setTimeout(fn, delay) { timers.set(++serial, {fn, delay}); return serial; },
    clearTimeout(id) { timers.delete(id); },
    finish(op, message) {
      if (box.active !== op) return;
      box.active = null;
      timers.delete(op.deadline);
      if (op.stream) for (const t of op.stream.getTracks()) {
        if (op.trackEnded) t.removeEventListener('ended', op.trackEnded);
        t.stop();
      }
      calls.closes++;
      status.textContent = message;
    }, failure(op, error) { box.finish(op, error.message); },
    fast: {profile: rate => ({rate, symbol: 2}), probeSamples: () => new Float32Array(2)},
    findProbeLag: () => -1};
  vm.runInNewContext(code, box);
  return {click: () => click(), box, timers, calls, status,
    grant: () => microphone.resolve(stream), resume: () => resume.resolve(),
    expire() {
      const timer = timers.get(box.active.deadline);
      assert.equal(timer?.delay, 60_000);
      timer.fn();
    }};
}

test('probe permission timeout releases a late microphone grant without changing modulation', async () => {
  const h = fixture(), pending = h.click();
  h.expire();
  assert.equal(h.box.active, null);
  assert.match(h.status.textContent, /startup timed out/i);
  h.grant(); h.resume(); await pending;
  assert.deepEqual(h.calls, {stops: 1, closes: 1, inputs: 0, listeners: 0});
  assert.equal(h.timers.size, 0);
  assert.equal(h.box.modeSelect.value, 'qam16');
});

test('probe audio resume timeout releases the already granted microphone', async () => {
  const h = fixture(), pending = h.click();
  h.grant(); await flush();
  assert.equal(h.calls.listeners, 1);
  h.expire(); h.resume(); await pending;
  assert.deepEqual(h.calls, {stops: 1, closes: 1, inputs: 0, listeners: 0});
  assert.equal(h.box.active, null);
  assert.equal(h.timers.size, 0);
});

test('successful probe startup replaces the deadline with the six-second capture timer', async () => {
  const h = fixture(), pending = h.click();
  const startup = h.box.active.deadline;
  assert.equal(h.timers.get(startup)?.delay, 60_000);
  h.grant(); h.resume(); await pending;
  assert.equal(h.calls.inputs, 1);
  assert.equal(h.timers.has(startup), false);
  assert.equal(h.timers.size, 1);
  const capture = h.timers.get(h.box.active.deadline);
  assert.equal(capture.delay, 6000);
  capture.fn();
  assert.equal(h.box.active, null);
  assert.equal(h.box.modeSelect.value, 'qpsk');
  assert.equal(h.calls.stops, 1);
  assert.equal(h.timers.size, 0);
});
