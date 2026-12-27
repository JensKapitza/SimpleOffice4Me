import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const playStart = source.indexOf('  async function playProbe(');
const playEnd = source.indexOf('\n  function findProbeLag', playStart);
const clickStart = source.indexOf('  if (probeSend) probeSend.addEventListener');
const clickEnd = source.indexOf('\n  if (probeListen)', clickStart);
assert.ok(playStart >= 0 && playEnd > playStart && clickStart > playEnd && clickEnd > clickStart);
const helperStart = source.indexOf('  function openFastAudioContext(');
const helperEnd = source.indexOf('  function failure(', helperStart);
assert.ok(helperStart >= 0 && helperEnd > helperStart);
const audioContextHelper = source.slice(helperStart, helperEnd);
const code = audioContextHelper + '\n' + source.slice(playStart, playEnd) + '\n' + source.slice(clickStart, clickEnd);

function harness({resume, startError = false} = {}) {
  let click, timerId = 0;
  const timers = new Map(), calls = {starts: 0, stops: 0, closes: 0, disconnects: 0};
  const status = {textContent: ''};
  const probeSend = {disabled: false, addEventListener(_name, fn) { click = fn; }};
  const sourceNode = {connect() {}, disconnect() { calls.disconnects++; },
    start() { calls.starts++; if (startError) throw Error('audio'); }, stop() { calls.stops++; }};
  class AudioContext {
    sampleRate = 48000;
    async resume() { await resume; }
    createBuffer() { return {getChannelData: () => new Float32Array(2)}; }
    createBufferSource() { return sourceNode; }
    async close() { calls.closes++; }
  }
  const context = {active: null, preparing: false, status, probeSend, contextType: AudioContext,
    fast: {profile: rate => ({rate}), probeSamples: () => new Float32Array(2)},
    isFast: () => true, supported: () => true, msg: (_de, en) => en,
    setTimeout(fn) { timers.set(++timerId, fn); return timerId; },
    begin() { const op = {sources: new Set()}; context.active = op; update(); return op; },
    finish, update};
  function update() { probeSend.disabled = Boolean(context.active); }
  function finish(op, result) {
    if (context.active !== op) return;
    context.active = null;
    timers.delete(op.deadline);
    for (const node of op.sources) { node.onended = null; node.stop(); node.disconnect(); }
    op.sources.clear();
    op.ctx?.close();
    status.textContent = result;
    update();
  }
  vm.runInNewContext(code, context);
  return {click: () => click(), stop: () => finish(context.active, 'Stopped.'), calls, status,
    busy: () => Boolean(context.active), sourceNode, timers};
}

test('probe remains active until playback ends and prevents overlapping operations', async () => {
  const h = harness();
  await h.click();
  assert.equal(h.busy(), true);
  assert.equal(h.status.textContent, 'Sending the probe signal …');
  await h.click();
  assert.equal(h.calls.starts, 1);
  h.sourceNode.onended();
  assert.equal(h.busy(), false);
  assert.equal(h.status.textContent, 'Probe signal sent.');
  assert.equal(h.calls.closes, 1);
  assert.equal(h.timers.size, 0);
});

test('stop while audio context resumes prevents delayed playback', async () => {
  let resolve;
  const resume = new Promise(r => { resolve = r; });
  const h = harness({resume});
  const pending = h.click();
  assert.equal(h.busy(), true);
  h.stop();
  resolve();
  await pending;
  assert.equal(h.calls.starts, 0);
  assert.equal(h.calls.closes, 1);
  assert.equal(h.status.textContent, 'Stopped.');
});

test('stop during playback detaches late completion and releases audio', async () => {
  const h = harness();
  await h.click();
  const ended = h.sourceNode.onended;
  assert.equal(h.busy(), true);
  h.stop();
  ended();
  assert.equal(h.status.textContent, 'Stopped.');
  assert.equal(h.calls.stops, 1);
  assert.equal(h.calls.closes, 1);
});

test('failed playback releases the context and leaves no active operation', async () => {
  const h = harness({startError: true});
  await h.click();
  assert.equal(h.busy(), false);
  assert.equal(h.calls.closes, 1);
  assert.equal(h.status.textContent, 'Could not send the probe signal.');
  assert.equal(h.timers.size, 0);
});

test('probe timeout closes a stalled playback', async () => {
  const h = harness();
  await h.click();
  assert.equal(h.timers.size, 1);
  [...h.timers.values()][0]();
  assert.equal(h.busy(), false);
  assert.equal(h.calls.closes, 1);
  assert.equal(h.status.textContent, 'Could not send the probe signal.');
});
