import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import codec from '../static/js/acoustic_media_fast.js';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  async function hashFile(');
const end = source.indexOf('\n\n', source.indexOf('\n  }', source.indexOf('  function chunkFileRange(', start)));
assert.ok(start >= 0 && end > start);
const step = 1024 * 1024;
function fixture(valid = true) {
  const op = {}, reads = [], updates = [];
  const bytes = new Uint8Array(step * 2 + 5);
  if (valid) bytes.set([137, 80, 78, 71, 13, 10, 26, 10]);
  bytes[bytes.length - 1] = 123;
  const box = {active: op, fast: {mediaType: codec.mediaType, CHUNK: 10, META_FAST: 2, Sha256: class {
    hash = createHash('sha256');
    update(bytes) { updates.push(bytes.length); this.hash.update(bytes); }
    digest() { return this.hash.digest(); }
  }}};
  const api = vm.runInNewContext(source.slice(start, end) + '\n({hashFile, chunkFileRange});', box);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const chosen = {size: bytes.length, slice(from, to) {
    reads.push([from, to]);
    return {async arrayBuffer() { if (from === 0) await pending; return bytes.slice(from, to).buffer; }};
  }};
  return {api, op, chosen, bytes, reads, updates, release, cancel: () => { box.active = {}; }};
}

test('stopping before hashing reads no file chunks', async () => {
  const f = fixture(); f.cancel(); f.release();
  assert.equal(await f.api.hashFile(f.chosen, f.op), null);
  assert.deepEqual(f.reads, []);
});

test('stopping during a pending read prevents further reads and hashing', async () => {
  const f = fixture();
  const result = f.api.hashFile(f.chosen, f.op);
  f.cancel(); f.release();
  assert.equal(await result, null);
  assert.deepEqual(f.reads, [[0, step]]);
  assert.deepEqual(f.updates, []);
});

test('active hashing covers every byte including final short slice', async () => {
  const f = fixture(); f.release();
  const digest = await f.api.hashFile(f.chosen, f.op);
  assert.deepEqual(digest, createHash('sha256').update(f.bytes).digest());
  assert.deepEqual(f.updates, [step, step, 5]);
});

test('unknown media is rejected before hashing or reading another slice', async () => {
  const f = fixture(false); f.release();
  await assert.rejects(f.api.hashFile(f.chosen, f.op), /format/);
  assert.deepEqual(f.reads, [[0, step]]);
  assert.deepEqual(f.updates, []);
});

test('single-frame file reports only actual file bytes', () => {
  const f = fixture();
  for (const size of [1, 7, 8]) {
    assert.deepEqual(Array.from(f.api.chunkFileRange({size}, 0)), [0, size]);
  }
});

test('multi-frame byte ranges cover the file exactly', () => {
  const f = fixture();
  assert.deepEqual([0, 1, 2].map(i => Array.from(f.api.chunkFileRange({size: 19}, i))), [[0, 8], [8, 10], [18, 1]]);
});
