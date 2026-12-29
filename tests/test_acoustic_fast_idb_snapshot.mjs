import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_storage.js', import.meta.url), 'utf8');
const start = source.indexOf('  const hexId =');
const end = source.indexOf('\n  window.AcousticMediaStorage', start);
assert.ok(start >= 0 && end > start);
const code = source.slice(start, end);
const CHUNK = 1784, META_FAST = 56, count = 320;
const size = count * CHUNK - META_FAST;

function harness() {
  const data = new Map(), rawBatchSizes = [];
  let reads = 0;
  const indexedDB = {open() {
    const req = {result: {
      transaction() {
        const tx = {objectStore() {
          const run = action => {
            const req = {};
            queueMicrotask(() => { req.result = action(); tx.oncomplete(); });
            return req;
          };
          return {
            put(value, key) { return run(() => data.set(key, value)); },
            get(key) { return run(() => { reads++; return data.get(key); }); },
            delete() { return run(() => data.clear()); },
          };
        }};
        return tx;
      },
      close() {},
    }};
    queueMicrotask(() => req.onsuccess());
    return req;
  }};
  class ObservedBlob extends Blob {
    constructor(parts, options) {
      super(parts, options);
      rawBatchSizes.push(parts.reduce((sum, p) => sum + (p instanceof Uint8Array ? p.byteLength : 0), 0));
    }
  }
  const context = {
    navigator: {}, window: {indexedDB}, indexedDB, Blob: ObservedBlob, Uint8Array,
    crypto: {getRandomValues(bytes) { return bytes.fill(1); }},
    IDBKeyRange: {bound(lower, upper) { return {lower, upper}; }},
    fast: {CHUNK, META_FAST, Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(bytes) { this.hash.update(bytes); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: new Uint8Array(8), count, size},
  };
  return {data, rawBatchSizes, reads: () => reads,
    open: () => vm.runInNewContext(code + '\nopenSink(meta);', context)};
}

async function populate(h) {
  const sink = await h.open(), hash = createHash('sha256');
  assert.equal(sink.kind, 'idb');
  for (let i = 0; i < count; i++) {
    const bytes = new Uint8Array(CHUNK - (i === 0 ? META_FAST : 0)).fill(i % 251);
    hash.update(bytes);
    await sink.write(i, bytes);
  }
  return {sink, hash: hash.digest()};
}

test('IndexedDB verification snapshots bounded raw-byte batches without a second storage read', async () => {
  const h = harness(), {sink, hash} = await populate(h);
  try {
    assert.equal(await sink.verify(hash), true);
    assert.ok(h.rawBatchSizes.filter(n => n > 0).length > 1);
    assert.ok(Math.max(...h.rawBatchSizes) <= 256 * 1024 + CHUNK);
    h.data.clear();
    const blob = await sink.toBlob('application/octet-stream');
    assert.equal(blob.size, size);
    assert.deepEqual(createHash('sha256').update(new Uint8Array(await blob.arrayBuffer())).digest(), hash);
    assert.equal(h.reads(), count);
  } finally { await sink.close(); }
});

test('superseded IndexedDB verification stops reading instead of materializing another snapshot', async () => {
  const h = harness(), {sink, hash} = await populate(h);
  try {
    const first = sink.verify(hash);
    const second = sink.verify(hash);
    assert.equal(await first, false);
    assert.equal(await second, true);
    assert.equal(h.reads(), count + 1);
  } finally { await sink.close(); }
});

test('closing during IndexedDB verification does not continue reading or publish a snapshot', async () => {
  const h = harness(), {sink, hash} = await populate(h);
  const verification = sink.verify(hash);
  const closing = sink.close();
  await closing;
  assert.equal(await verification, false);
  assert.equal(h.reads(), 1);
  await assert.rejects(sink.toBlob('application/octet-stream'), /storage-closed/);
});
