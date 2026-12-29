import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(process.env.ACOUSTIC_STARTUP_SOURCE || new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  receive.addEventListener(');
const end = source.indexOf('  resume.addEventListener(', start);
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
  const calls = {stops: 0, closes: 0, listens: 0, listeners: 0};
  let click, serial = 0;
  const track = {readyState: 'live', stop() { calls.stops++; },
    addEventListener() { calls.listeners++; }, removeEventListener() { calls.listeners--; }};
  const stream = {getTracks: () => [track]};
  const box = {active: null, preparing: false, status, supported: () => true, isFast: () => true,
    receive: {addEventListener(_event, fn) { click = fn; }},
    navigator: {mediaDevices: {getUserMedia: () => microphone.promise}},
    clearResult() {}, begin() { return box.active = {}; }, msg: (_de, en) => en,
    openFastAudioContext(op) { op.ctx = {sampleRate: 48000, resume: () => resume.promise}; },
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
    fast: {profile: rate => ({rate})}, fastMode: () => 'qpsk',
    listenFast(op) {
      calls.listens++;
      op.deadline = box.setTimeout(() => box.finish(op, 'No signal'), 45_000);
    }};
  vm.runInNewContext(code, box);
  return {click: () => click(), box, timers, calls, status,
    grant: () => microphone.resolve(stream), resume: () => resume.resolve(),
    expire() {
      const timer = timers.get(box.active.deadline);
      assert.equal(timer?.delay, 60_000);
      timer.fn();
    }};
}

test('pending microphone permission times out and late permission is released', async () => {
  const h = fixture(), pending = h.click();
  h.expire();
  assert.equal(h.box.active, null);
  assert.match(h.status.textContent, /startup timed out/i);
  h.grant(); h.resume();
  await pending;
  assert.deepEqual(h.calls, {stops: 1, closes: 1, listens: 0, listeners: 0});
  assert.equal(h.timers.size, 0);
});

test('pending audio resume times out after permission and releases the live microphone', async () => {
  const h = fixture(), pending = h.click();
  h.grant(); await flush();
  assert.equal(h.calls.listeners, 1);
  h.expire();
  h.resume(); await pending;
  assert.deepEqual(h.calls, {stops: 1, closes: 1, listens: 0, listeners: 0});
  assert.equal(h.box.active, null);
  assert.equal(h.timers.size, 0);
});

test('successful startup replaces its timer with signal acquisition timer', async () => {
  const h = fixture(), pending = h.click();
  const startup = h.box.active.deadline;
  assert.equal(h.timers.get(startup)?.delay, 60_000);
  h.grant(); h.resume(); await pending;
  assert.equal(h.calls.listens, 1);
  assert.equal(h.timers.has(startup), false);
  assert.equal(h.timers.size, 1);
  assert.equal(h.timers.get(h.box.active.deadline).delay, 45_000);
});
