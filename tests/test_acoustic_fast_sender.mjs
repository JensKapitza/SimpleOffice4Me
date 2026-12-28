import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import codec from '../static/js/acoustic_media_fast.js';

// Exercise the actual streaming sender with deterministic File and WebAudio doubles.
// The separate codec suite exercises the physical wire encoding/decoding.
const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  async function sendFast(');
const end = source.indexOf('\n  send.addEventListener(', start);
assert.ok(start >= 0);
const sender = source.slice(start, end < 0 ? undefined : end);
const flush = () => new Promise(resolve => setImmediate(resolve));

function fixture({holdFirst = false, failFirst = false, size = 35, malformedAt = -1, readDelta = 0} = {}) {
  const starts = [], reads = [], errors = [], results = [];
  let release, timer, first = true, seq = 0;
  const pending = new Promise(resolve => { release = resolve; });
  const ctx = {
    currentTime: 0, sampleRate: 100, destination: {},
    createBuffer(_channels, length) {
      const data = new Float32Array(length);
      return {data, getChannelData: () => data};
    },
    createBufferSource() {
      return {connect() {}, disconnect() {}, start(at) {
        starts.push({at, now: ctx.currentTime, seq: this.buffer.data[0], index: this.buffer.data[1]});
      }};
    },
  };
  const op = {ctx, sources: new Set()};
  const chosen = {size, slice(start, end) {
    return {async arrayBuffer() {
      reads.push(start);
      if (first) {
        first = false;
        if (holdFirst) await pending;
        if (failFirst) throw Error('file read failed');
      }
      return new Uint8Array(Math.min(end, size) - start + (start === malformedAt ? readDelta : 0)).fill(start).buffer;
    }};
  }};
  const fast = {
    CHUNK: 10, META_FAST: 2,
    createSession: (_hash, size) => ({size, count: Math.ceil((size + 2) / 10)}),
    profile: () => ({rate: 100}),
    createEncoder: () => ({encode(payload) {
      const samples = new Float32Array(50);
      samples[0] = seq++; samples[1] = payload.index;
      return samples;
    }}),
    chunkPayload(_session, index, read) {
      const start = index === 0 ? 0 : index * 10 - 2;
      assert.equal(read(start, 1)[0], start);
      return {index};
    },
    duration: () => 10,
  };
  const box = {
    fast, active: op, status: {}, progress: {}, msg: (_de, en) => en,
    hashFile: async () => new Uint8Array(32),
    chunkFileRange(session, index) {
      const start = index === 0 ? 0 : index * 10 - 2;
      return [start, Math.min(index === 0 ? 8 : 10, session.size - start)];
    },
    setInterval(fn) { timer = fn; return 1; }, setTimeout() { return 2; }, clearTimeout() {},
    failure(_op, error) { errors.push(error); box.active = null; },
    finish(_op, result) { results.push(result); box.active = null; },
  };
  const run = vm.runInNewContext(sender + '\nsendFast;', box);
  return {starts, reads, errors, results, ctx, op, release,
    begin: () => run(op, chosen, 'qpsk', 0),
    tick: () => timer(), cancel: () => { box.active = null; }};
}

test('slow first read cannot reorder payloads or anchor playback in the past', async () => {
  const f = fixture({holdFirst: true});
  await f.begin();
  f.ctx.currentTime = 5;
  f.tick(); f.tick(); await flush();
  assert.deepEqual(f.reads, [0]);
  assert.equal(f.starts.length, 0);
  f.release(); await flush();
  f.tick();
  f.ctx.currentTime = 5.5; f.tick();
  assert.deepEqual(f.starts.map(x => [x.seq, x.index]), [[0, 0], [1, 1], [2, 2], [3, 3]]);
  assert.ok(f.starts.every(x => x.at > x.now));
  assert.equal(f.errors.length, 0);
});

test('after playback begins, an expired scheduling slot stops instead of replaying late', async () => {
  const f = fixture();
  await f.begin(); await flush(); f.tick();
  assert.equal(f.starts.length, 3);
  f.ctx.currentTime = 10; f.tick();
  assert.equal(f.starts.length, 3);
  assert.match(f.results[0], /interrupted.*send again/i);
});

test('cancelling during a read prevents any later audio scheduling', async () => {
  const f = fixture({holdFirst: true});
  await f.begin(); f.cancel(); f.release(); await flush(); f.tick();
  assert.equal(f.starts.length, 0);
  assert.deepEqual(f.reads, [0]);
});

test('the producer keeps at most eight encoded frames ahead', async () => {
  const f = fixture({size: 200});
  await f.begin(); await flush();
  assert.equal(f.reads.length, 8);
  f.tick(); await flush();
  assert.equal(f.reads.length, 11);
});

test('a timer-side WebAudio exception goes through the transfer failure path', async () => {
  const f = fixture();
  await f.begin(); await flush();
  f.ctx.createBufferSource = () => { throw Error('audio source unavailable'); };
  assert.doesNotThrow(() => f.tick());
  assert.match(f.errors[0].message, /audio source unavailable/);
});


test('short transfers start when all available frames are buffered', async () => {
  for (const [size, count] of [[1, 1], [15, 2]]) {
    const f = fixture({size});
    await f.begin(); await flush(); f.tick();
    assert.equal(f.starts.length, count);
    assert.ok(f.starts.every(x => x.at > x.now));
    assert.equal(f.errors.length, 0);
  }
});

test('a rejected file read fails without scheduling audio or retrying', async () => {
  const f = fixture({failFirst: true});
  await f.begin(); await flush(); f.tick();
  assert.deepEqual(f.reads, [0]);
  assert.equal(f.starts.length, 0);
  assert.match(f.errors[0].message, /file read failed/);
});

for (const [label, offset, delta] of [
  ['short first', 0, -1], ['long first', 0, 1],
  ['short final', 28, -1], ['long final', 28, 1],
]) {
  test('streaming sender rejects a ' + label + ' file read', async () => {
    const f = fixture({malformedAt: offset, readDelta: delta});
    await f.begin(); await flush(); f.tick();
    assert.deepEqual(f.reads, offset === 0 ? [0] : [0, 8, 18, 28]);
    assert.equal(f.starts.length, 0);
    assert.equal(f.errors.length, 1);
    assert.equal(f.errors[0].message, 'file-read');
  });
}

test('cancellation wins over a malformed pending streaming read', async () => {
  const f = fixture({holdFirst: true, malformedAt: 0, readDelta: -1});
  await f.begin(); f.cancel(); f.release(); await flush(); f.tick();
  assert.deepEqual(f.reads, [0]);
  assert.equal(f.starts.length, 0);
  assert.equal(f.errors.length, 0);
});

const hashStart = source.indexOf('  async function hashFile(');
const hashEnd = source.indexOf('\n  function chunkFileRange(', hashStart);
assert.ok(hashStart >= 0 && hashEnd > hashStart);
const hashSource = source.slice(hashStart, hashEnd);
const MIB = 1024 * 1024;

const pngMagic = [137, 80, 78, 71, 13, 10, 26, 10];

function hashFixture(length, prefix = pngMagic) {
  const op = {}, reads = [];
  const box = {fast: codec, active: op};
  const run = vm.runInNewContext(hashSource + '\nhashFile;', box);
  const file = {size: MIB + 1, slice(start, end) {
    reads.push(start);
    return {async arrayBuffer() {
      const bytes = new Uint8Array(length(start, end));
      if (start === 0) bytes.set(prefix.slice(0, bytes.length));
      return bytes.buffer;
    }};
  }};
  return {reads, hash: () => run(file, op)};
}

for (const [label, offset, delta] of [
  ['short full', 0, -1], ['long full', 0, 1],
  ['short final', MIB, -1], ['long final', MIB, 1],
]) {
  test('hash preflight rejects a ' + label + ' file read', async () => {
    const f = hashFixture((start, end) => end - start + (start === offset ? delta : 0));
    await assert.rejects(f.hash(), /file-read/);
    assert.deepEqual(f.reads, offset === 0 ? [0] : [0, MIB]);
  });
}

test('hash preflight preserves the digest across a partial final slice', async () => {
  const f = hashFixture((start, end) => end - start);
  const expected = new Uint8Array(MIB + 1);
  expected.set(pngMagic);
  assert.deepEqual(await f.hash(), codec.sha256(expected));
  assert.deepEqual(f.reads, [0, MIB]);
});

test('hash preflight respects cancellation before a malformed read returns', async () => {
  const op = {}, box = {fast: codec, active: op};
  const run = vm.runInNewContext(hashSource + '\nhashFile;', box);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const result = run({size: 2, slice: () => ({arrayBuffer: () => pending})}, op);
  box.active = null;
  release(new Uint8Array(0).buffer);
  assert.equal(await result, null);
});

test('hash preflight rejects unsupported content before reading further slices', async () => {
  const f = hashFixture((start, end) => end - start, [60, 104, 116, 109, 108]);
  await assert.rejects(f.hash(), /format/);
  assert.deepEqual(f.reads, [0]);
});

for (const prefix of [[255, 216, 255], pngMagic, [82, 73, 70, 70, 0, 0, 0, 0, 87, 69, 66, 80], [79, 103, 103, 83], [73, 68, 51]]) {
  test('hash preflight accepts supported media signature ' + prefix.join(','), async () => {
    const f = hashFixture((start, end) => end - start, prefix);
    const expected = new Uint8Array(MIB + 1);
    expected.set(prefix);
    assert.deepEqual(await f.hash(), codec.sha256(expected));
  });
}
