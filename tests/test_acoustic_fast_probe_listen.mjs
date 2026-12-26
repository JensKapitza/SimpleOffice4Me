import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  if (probeListen) probeListen.addEventListener');
const end = source.indexOf('\n  save.addEventListener', start);
assert.ok(start >= 0 && end > start);
const code = source.slice(start, end);

function harness({resume, ended = false, noTracks = false} = {}) {
  let click, timerId = 0, onEnded;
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
    isFast: () => true, supported: () => true, msg: (_de, en) => en, findProbeLag: () => -1,
    setTimeout(fn) { timers.set(++timerId, fn); return timerId; },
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
