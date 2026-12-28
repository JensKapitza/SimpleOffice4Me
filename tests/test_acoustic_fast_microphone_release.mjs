import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(process.env.ACOUSTIC_RELEASE_SOURCE || new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const completion = source.match(/      if \(received\.size === meta\.count\) \{[\s\S]*?\n      }/)[0];

function setup({count = 1, received = 1} = {}) {
  const events = [], listeners = new Set(), trackEnded = () => { events.push('ended'); ctx.active = null; };
  listeners.add(trackEnded);
  const track = {removeEventListener(name, callback) {
    assert.equal(name, 'ended'); listeners.delete(callback); events.push('detach');
  }, stop() { events.push('stop'); for (const listener of listeners) listener(); }};
  const op = {processor: {onaudioprocess() {}}, stream: {getTracks: () => [track]}, trackEnded, deadline: 1};
  const status = {textContent: 'Receiving the file'}, timers = new Map([[1, {callback: () => finish(op, 'File incomplete'), delay: 1}]]);
  let nextTimer = 1, reason;
  function finish(_op, message) {
    events.push('finish'); reason = message; ctx.active = null; timers.delete(op.deadline);
  }
  let resolve;
  const verification = new Promise(r => { resolve = r; });
  const sink = {kind: 'opfs', verify() { events.push('verify'); return verification; },
    async toBlob() { events.push('blob'); return {}; }};
  op.sink = sink;
  const ctx = vm.createContext({op, active: op, received: {size: received}, meta: {count, hash: []}, sink,
    media: ['image/png', 'bild.png'], msg: (_de, en) => en, status,
    clearTimeout(id) { timers.delete(id); },
    setTimeout(callback, delay) { timers.set(++nextTimer, {callback, delay}); return nextTimer; },
    failure() { events.push('failure'); }, showFastResult() { events.push('publish'); },
    finish});
  const run = () => vm.runInContext('(async () => {\n' + completion + '\n})()', ctx);
  return {ctx, op, events, run, resolve, status, timers, reason: () => reason};
}

test('all stored blocks release microphone before pending verification', async () => {
  const h = setup();
  const pending = h.run();
  assert.deepEqual(h.events, ['detach', 'stop', 'verify']);
  assert.equal(h.op.processor.onaudioprocess, null);
  assert.equal(h.op.stream, null);
  assert.equal(h.ctx.active, h.op);
  h.resolve(true);
  await pending;
  assert.deepEqual(h.events, ['detach', 'stop', 'verify', 'blob', 'publish', 'finish']);
  assert.equal(h.op.sink, null);
});

test('incomplete reception keeps the microphone active', async () => {
  const h = setup({count: 2});
  await h.run();
  assert.deepEqual(h.events, []);
  assert.equal(typeof h.op.processor.onaudioprocess, 'function');
  assert.ok(h.op.stream);
  assert.equal(h.op.deadline, 1);
  assert.equal(h.timers.size, 1);
});

test('failed digest does not publish after microphone release', async () => {
  const h = setup();
  const pending = h.run();
  h.resolve(false);
  await pending;
  assert.deepEqual(h.events, ['detach', 'stop', 'verify', 'failure']);
});

test('stopping pending verification cannot publish a result', async () => {
  const h = setup();
  const pending = h.run();
  h.ctx.active = null;
  h.resolve(true);
  await pending;
  assert.deepEqual(h.events, ['detach', 'stop', 'verify']);
});

test('stored file replaces receive deadline with bounded verification deadline', async () => {
  const h = setup();
  const pending = h.run();
  assert.equal(h.timers.has(1), false);
  assert.equal(h.timers.size, 1);
  assert.equal(h.timers.get(h.op.deadline).delay, 15 * 60 * 1000);
  assert.match(h.status.textContent, /SHA-256/);
  h.resolve(true);
  await pending;
  assert.equal(h.timers.size, 0);
});

test('verification deadline reports verification timeout and blocks late publication', async () => {
  const h = setup();
  const pending = h.run();
  h.timers.get(h.op.deadline).callback();
  assert.match(h.reason(), /verification timed out/i);
  h.resolve(true);
  await pending;
  assert.deepEqual(h.events, ['detach', 'stop', 'verify', 'finish']);
  assert.equal(h.timers.size, 0);
});
