import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(process.env.ACOUSTIC_OPEN_SOURCE || new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  function listenFast(op, profile) {');
const end = source.indexOf('\n  async function startReceiving', start);
assert.ok(start >= 0);
const receiver = source.slice(start, end < 0 ? undefined : end);
const flush = () => new Promise(resolve => setImmediate(resolve));

function harness() {
  const timers = new Map(), status = {textContent: ''};
  const calls = {opens: 0, writes: 0, closes: 0, results: 0};
  let nextTimer = 0, emit, resolve;
  const opening = new Promise(r => { resolve = r; });
  const sink = {async write() { calls.writes++; }, async close() { calls.closes++; }};
  const node = () => ({connect() {}, gain: {value: 1}});
  const op = {ctx: {createMediaStreamSource: node, createScriptProcessor: node, createGain: node}, stream: {}};
  const meta = {id: 'test', size: 1800, count: 2, mode: 'qpsk'};
  const ctx = {active: op, op, status, progress: {},
    fast: {META_FAST: 56, CHUNK: 1784, Decoder: class { constructor(_profile, cb) { emit = cb; } },
      parseMeta: () => meta, matchesSession: frame => frame.key === meta.id,
      mediaType: () => ['image/png', 'image.png'], duration: () => 10},
    openSink() { calls.opens++; return opening; }, msg: (_de, en) => en,
    setTimeout(callback, delay) { timers.set(++nextTimer, {callback, delay}); return nextTimer; },
    clearTimeout(id) { timers.delete(id); },
    finish(_op, reason) { ctx.active = null; timers.delete(op.deadline); status.textContent = reason; },
    failure(_op, error) { ctx.finish(op, error.message); }, showFastResult() { calls.results++; }};
  vm.runInNewContext(receiver + '\nlistenFast(op, {mode: "qpsk", rate: 48000});', ctx);
  return {op, ctx, status, timers, calls, release: () => resolve(sink),
    frame(key = meta.id) { emit({seq: 0, mode: 0, key, payload: new Uint8Array(1784)}); }};
}

test('valid metadata replaces the no-signal timer before asynchronous storage opening', async () => {
  const h = harness(), initial = h.op.deadline;
  h.frame();
  assert.notEqual(h.op.deadline, initial);
  assert.equal(h.timers.has(initial), false);
  assert.equal(h.timers.get(h.op.deadline).delay, 45_000);
  assert.match(h.status.textContent, /preparing.*storage/i);
  await flush();
  assert.equal(h.calls.opens, 1);
  h.release();
  await flush();
  assert.equal(h.calls.writes, 1);
  assert.equal(h.timers.size, 1);
  assert.equal(h.timers.get(h.op.deadline).delay, 910_000);
});

test('foreign metadata leaves the no-signal deadline untouched', async () => {
  const h = harness(), initial = h.op.deadline;
  h.frame('foreign');
  await flush();
  assert.equal(h.op.deadline, initial);
  assert.equal(h.calls.opens, 0);
  assert.equal(h.timers.size, 1);
});

test('duplicates do not extend the storage deadline; late sink is closed after timeout', async () => {
  const h = harness();
  h.frame();
  await flush();
  const storageTimer = h.op.deadline;
  h.frame(); h.frame();
  assert.equal(h.op.deadline, storageTimer);
  h.timers.get(storageTimer).callback();
  assert.match(h.status.textContent, /storage.*timed out/i);
  h.release();
  await flush();
  assert.equal(h.calls.closes, 1);
  assert.equal(h.calls.writes, 0);
  assert.equal(h.calls.results, 0);
  assert.equal(h.timers.size, 0);
});
