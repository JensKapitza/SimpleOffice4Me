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
  const op = {processor: {onaudioprocess() {}}, stream: {getTracks: () => [track]}, trackEnded};
  let resolve;
  const verification = new Promise(r => { resolve = r; });
  const sink = {kind: 'opfs', verify() { events.push('verify'); return verification; },
    async toBlob() { events.push('blob'); return {}; }};
  op.sink = sink;
  const ctx = vm.createContext({op, active: op, received: {size: received}, meta: {count, hash: []}, sink,
    media: ['image/png', 'bild.png'], msg: (_de, en) => en,
    failure() { events.push('failure'); }, showFastResult() { events.push('publish'); },
    finish() { events.push('finish'); }});
  const run = () => vm.runInContext('(async () => {\n' + completion + '\n})()', ctx);
  return {ctx, op, events, run, resolve};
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
