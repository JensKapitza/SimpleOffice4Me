import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import codec from '../static/js/acoustic_media_fast.js';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  function listenFast(op, profile) {');
const end = source.indexOf('\n  async function startReceiving', start);
assert.ok(start >= 0 && end > start);
const receiver = source.slice(start, end);
const flush = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
}
function harness({opening, writing, verifying, size = 1800, mode = 'qpsk', metaMode = mode, prefix = [137, 80, 78, 71, 13, 10, 26, 10]} = {}) {
  const id = Uint8Array.of(1, 2, 3, 4, 5, 6, 7, 8);
  const meta = {id, size, count: Math.ceil((size + 56) / 1784), mode: metaMode, hash: new Uint8Array(32)};
  const calls = {opens: 0, writes: [], closes: 0, verifies: 0, blobs: 0, results: 0, errors: []};
  const sink = {
    async write(index, bytes, offset) { calls.writes.push({index, size: bytes.length, offset}); await writing?.promise; },
    async close() { calls.closes++; },
    async verify() { calls.verifies++; return verifying ? await verifying.promise : true; },
    async toBlob() { calls.blobs++; return {}; },
  };
  let emit, timer = 0;
  const timers = new Set();
  const node = () => ({connect() {}, gain: {value: 1}});
  const op = {ctx: {createMediaStreamSource: node, createScriptProcessor: node, createGain: node}, stream: {}};
  const progress = {hidden: true, value: 0};
  const status = {textContent: ''};
  const context = {
    active: op, Uint8Array, progress, status, op, mode,
    fast: {META_FAST: 56, CHUNK: 1784, Decoder: class { constructor(_profile, cb) { emit = cb; } },
      parseMeta: () => ({...meta}), matchesSession: codec.matchesSession, duration: () => 1, mediaType: codec.mediaType},
    openSink: async () => { calls.opens++; await opening?.promise; return sink; },
    setTimeout() { timers.add(++timer); return timer; },
    clearTimeout(id) { timers.delete(id); },
    msg: (_de, en) => en,
    showFastResult() { calls.results++; },
    failure(_op, error) { calls.errors.push(error); finish(); },
    finish,
  };
  function finish() {
    context.active = null;
    timers.delete(op.deadline);
    if (op.sink) op.sink.close();
    status.textContent = 'stopped';
  }
  vm.runInNewContext(receiver + '\nlistenFast(op, {mode, rate: 48000});', context);
  function frame(seq, overrides = {}) {
    const payload = new Uint8Array(1784);
    if (seq === 0) payload.set(prefix, 56);
    emit({seq, count: meta.count, key: id, mode: mode === 'qam16' ? 1 : 0, payload, ...overrides});
  }
  return {calls, frame, finish, progress, status, timers};
}

test('foreign frame zero does not open a sink or poison the next valid session', async () => {
  const h = harness();
  h.frame(0, {key: new Uint8Array(8)});
  await flush();
  assert.equal(h.calls.opens, 0);
  h.frame(0);
  h.frame(1);
  await flush();
  assert.equal(h.calls.results, 1);
});

test('inconsistent frame zero count or mode cannot open a sink', async () => {
  for (const bad of [{count: 3}, {mode: 1}]) {
    const h = harness();
    h.frame(0, bad);
    await flush();
    assert.equal(h.calls.opens, 0);
  }
});

test('subsequent frames in the wrong mode do not count as received', async () => {
  const h = harness();
  h.frame(0);
  h.frame(1, {mode: 1});
  await flush();
  assert.equal(h.calls.writes.length, 1);
  assert.equal(h.calls.verifies, 0);
  h.frame(1);
  await flush();
  assert.equal(h.calls.results, 1);
});

test('stop while storage is opening closes late sink without restarting reception', async () => {
  const opening = deferred();
  const h = harness({opening});
  h.frame(0);
  await flush();
  h.finish();
  opening.resolve();
  await flush();
  assert.equal(h.calls.closes, 1);
  assert.equal(h.calls.writes.length, 0);
  assert.equal(h.timers.size, 0);
  assert.equal(h.status.textContent, 'stopped');
});

test('stop while writing cannot update progress or start verification', async () => {
  const writing = deferred();
  const h = harness({writing, size: 20});
  h.frame(0);
  await flush();
  assert.equal(h.calls.writes.length, 1);
  h.finish();
  writing.resolve();
  await flush();
  assert.equal(h.progress.value, 0);
  assert.equal(h.calls.verifies, 0);
  assert.equal(h.status.textContent, 'stopped');
});

test('stop while verifying cannot read the result blob', async () => {
  const verifying = deferred();
  const h = harness({verifying, size: 20});
  h.frame(0);
  await flush();
  assert.equal(h.calls.verifies, 1);
  h.finish();
  verifying.resolve(true);
  await flush();
  assert.equal(h.calls.blobs, 0);
  assert.equal(h.calls.results, 0);
});

test('valid transfer still writes exact lengths and publishes only after verification', async () => {
  const h = harness();
  h.frame(0);
  h.frame(1);
  await flush();
  assert.deepEqual(h.calls.writes, [{index: 0, size: 1728, offset: 0}, {index: 1, size: 72, offset: 1728}]);
  assert.equal(h.calls.verifies, 1);
  assert.equal(h.calls.results, 1);
  assert.equal(h.calls.errors.length, 0);
});

test('metadata mode must agree with the selected receiver profile', async () => {
  const h = harness({metaMode: 'qam16'});
  h.frame(0);
  await flush();
  assert.equal(h.calls.opens, 0);
});

test('valid QAM-16 transfer remains supported', async () => {
  const h = harness({mode: 'qam16'});
  h.frame(0);
  h.frame(1);
  await flush();
  assert.equal(h.calls.results, 1);
  assert.equal(h.calls.verifies, 1);
});

test('slow storage opening aborts at the bounded receive backlog and closes a late sink', async () => {
  const opening = deferred();
  const h = harness({opening, size: 1784 * 100});
  h.frame(0);
  await flush();
  for (let i = 1; i < 64; i++) h.frame(i);
  assert.equal(h.calls.errors.length, 0);
  h.frame(64);
  assert.equal(h.calls.errors.length, 1);
  assert.equal(h.calls.errors[0].message, 'storage-backpressure');
  h.frame(65);
  opening.resolve();
  await flush();
  assert.equal(h.calls.closes, 1);
  assert.equal(h.calls.writes.length, 0);
  assert.equal(h.calls.results, 0);
  assert.equal(h.timers.size, 0);
});

test('slow storage writing aborts without late progress or publication', async () => {
  const writing = deferred();
  const h = harness({writing, size: 1784 * 100});
  h.frame(0);
  await flush();
  for (let i = 1; i <= 64; i++) h.frame(i);
  assert.equal(h.calls.errors.length, 1);
  assert.equal(h.calls.errors[0].message, 'storage-backpressure');
  writing.resolve();
  await flush();
  assert.equal(h.calls.closes, 1);
  assert.equal(h.calls.writes.length, 1);
  assert.equal(h.progress.value, 0);
  assert.equal(h.calls.verifies, 0);
  assert.equal(h.calls.results, 0);
});

test('a drained backlog releases capacity and a large healthy transfer completes', async () => {
  const writing = deferred();
  const size = 1784 * 100;
  const h = harness({writing, size});
  h.frame(0);
  await flush();
  for (let i = 1; i < 64; i++) h.frame(i);
  assert.equal(h.calls.errors.length, 0);
  writing.resolve();
  await flush();
  assert.equal(h.calls.writes.length, 64);
  for (let i = 64; i <= 100; i++) h.frame(i);
  await flush();
  assert.equal(h.calls.writes.length, 101);
  assert.equal(h.progress.value, size);
  assert.equal(h.calls.results, 1);
  assert.equal(h.calls.errors.length, 0);
});


test('duplicates of a block currently being written do not exhaust the backlog', async () => {
  const writing = deferred();
  const h = harness({writing});
  h.frame(0);
  await flush();
  for (let i = 0; i < 80; i++) h.frame(0);
  h.frame(1);
  writing.resolve();
  await flush();
  assert.equal(h.calls.errors.length, 0);
  assert.deepEqual(h.calls.writes.map(x => x.index), [0, 1]);
  assert.equal(h.calls.results, 1);
});

test('duplicates of a queued block do not displace other valid blocks', async () => {
  const writing = deferred();
  const h = harness({writing, size: 4000});
  h.frame(0);
  await flush();
  for (let i = 0; i < 80; i++) h.frame(1);
  h.frame(2);
  writing.resolve();
  await flush();
  assert.equal(h.calls.errors.length, 0);
  assert.deepEqual(h.calls.writes.map(x => x.index), [0, 1, 2]);
  assert.equal(h.calls.results, 1);
});

test('foreign, malformed and already written blocks cannot exhaust a known session backlog', async () => {
  const h = harness({size: 4000});
  h.frame(0);
  await flush();
  for (let i = 0; i < 80; i++) {
    h.frame(0);
    h.frame(1, {key: new Uint8Array(8)});
    h.frame(1, {payload: new Uint8Array(1)});
    h.frame(99);
  }
  h.frame(1);
  h.frame(2);
  await flush();
  assert.equal(h.calls.errors.length, 0);
  assert.deepEqual(h.calls.writes.map(x => x.index), [0, 1, 2]);
  assert.equal(h.calls.results, 1);
});

test('frames before valid metadata cannot fill the storage backlog', async () => {
  const h = harness();
  for (let i = 0; i < 80; i++) {
    h.frame(1);
    h.frame(0, {key: new Uint8Array(8)});
    h.frame(0, {mode: 1});
  }
  await flush();
  assert.equal(h.calls.errors.length, 0);
  assert.equal(h.calls.opens, 0);
  h.frame(0);
  h.frame(1);
  await flush();
  assert.equal(h.calls.results, 1);
});

test('duplicates and foreign frames while storage opens cannot exhaust the backlog', async () => {
  const opening = deferred();
  const h = harness({opening, size: 4000});
  h.frame(0);
  await flush();
  assert.equal(h.calls.opens, 1);
  for (let i = 0; i < 80; i++) {
    h.frame(0);
    h.frame(1);
    h.frame(2, {key: new Uint8Array(8)});
    h.frame(2, {payload: new Uint8Array(1)});
  }
  h.frame(2);
  opening.resolve();
  await flush();
  assert.equal(h.calls.errors.length, 0);
  assert.equal(h.calls.opens, 1);
  assert.deepEqual(h.calls.writes.map(x => x.index), [0, 1, 2]);
  assert.equal(h.calls.results, 1);
});

test('one decoder burst reserves the first and subsequent blocks before asynchronous writes', async () => {
  const h = harness({mode: 'qam16'});
  for (let i = 0; i < 80; i++) {
    h.frame(0);
    h.frame(1);
  }
  await flush();
  assert.equal(h.calls.errors.length, 0);
  assert.equal(h.calls.opens, 1);
  assert.deepEqual(h.calls.writes.map(x => x.index), [0, 1]);
  assert.equal(h.calls.verifies, 1);
  assert.equal(h.calls.results, 1);
});

for (const [prefix, size] of [[[60, 104, 116, 109, 108], 20], [[137, 80, 78, 71, 13, 10, 26, 10], 2]]) {
  test('unsupported or padded media signature cannot allocate storage: ' + size, async () => {
    const h = harness({prefix, size});
    h.frame(0);
    await flush();
    assert.equal(h.calls.opens, 0);
    assert.equal(h.calls.writes.length, 0);
    assert.equal(h.calls.verifies, 0);
    assert.equal(h.calls.blobs, 0);
    assert.equal(h.calls.results, 0);
    assert.equal(h.calls.errors[0]?.message, 'format');
  });
}
