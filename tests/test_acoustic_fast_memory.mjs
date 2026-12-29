import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_storage.js', import.meta.url), 'utf8');
const start = source.indexOf('    const parts = new Map();', source.indexOf('  async function openSink(meta) {'));
const end = source.indexOf('\n  window.AcousticMediaStorage', start);
assert.ok(start >= 0 && end > start);
const memory = 'function openMemory(meta) {\n' + source.slice(start, end);
const digest = bytes => createHash('sha256').update(bytes).digest();
const data = Uint8Array.of(1, 2, 3, 4, 5);
const mime = 'application/octet-stream';
function open(size = 5) {
  return vm.runInNewContext(memory + '\nopenMemory(meta);', {
    meta: {size, count: 2}, Blob, Uint8Array,
    fast: {CHUNK: 4, META_FAST: 2, Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(bytes) { this.hash.update(bytes); }
      digest() { return this.hash.digest(); }
    }},
  });
}
async function populate(sink) {
  await sink.write(1, data.slice(2));
  await sink.write(0, data.slice(0, 2));
}

test('memory fallback denies download until the exact complete file is verified', async () => {
  const sink = open();
  await populate(sink);
  await assert.rejects(sink.toBlob(mime), /digest/);
  assert.equal(await sink.verify(digest(data)), true);
  assert.deepEqual(new Uint8Array(await (await sink.toBlob(mime)).arrayBuffer()), data);
});

test('matching digest cannot excuse missing, extra or incorrectly sized blocks', async () => {
  for (const blocks of [ [[0, data]], [[0, data.slice(0, 1)], [1, data.slice(1)]],
    [[0, data.slice(0, 2)], [2, data.slice(2)]],
    [[0, data.slice(0, 2)], [1, data.slice(2)], [2, new Uint8Array(0)]] ]) {
    const sink = open();
    for (const [index, bytes] of blocks) await sink.write(index, bytes);
    assert.equal(await sink.verify(digest(data)), false);
    await assert.rejects(sink.toBlob(mime), /digest/);
  }
});

test('writing again invalidates previous verification even with identical bytes', async () => {
  const sink = open();
  await populate(sink);
  assert.equal(await sink.verify(digest(data)), true);
  await sink.write(1, data.slice(2));
  await assert.rejects(sink.toBlob(mime), /digest/);
  assert.equal(await sink.verify(digest(data)), true);
  const replacement = Uint8Array.of(8, 8, 8);
  await sink.write(1, replacement);
  await assert.rejects(sink.toBlob(mime), /digest/);
  assert.equal(await sink.verify(digest(data)), false);
});

test('a failed repeat verification revokes access and close prevents all operations', async () => {
  const sink = open();
  await populate(sink);
  assert.equal(await sink.verify(digest(data)), true);
  assert.equal(await sink.verify(new Uint8Array(32)), false);
  await assert.rejects(sink.toBlob(mime), /digest/);
  await sink.close();
  await sink.close();
  await assert.rejects(sink.write(0, data), /storage-closed/);
  await assert.rejects(sink.verify(digest(data)), /storage-closed/);
  await assert.rejects(sink.toBlob(mime), /storage-closed/);
});

test('input mutations and writes after publication cannot change a verified blob', async () => {
  const sink = open(), first = data.slice(0, 2);
  await sink.write(0, first);
  first.fill(9);
  await sink.write(1, data.slice(2));
  assert.equal(await sink.verify(digest(data)), true);
  const blob = await sink.toBlob(mime);
  await sink.write(0, Uint8Array.of(8, 8));
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), data);
});

test('memory fallback accepts the 16 MiB boundary without preallocating file bytes', async () => {
  const sink = open(16 * 1024 * 1024);
  assert.equal(sink.kind, 'memory');
  await sink.close();
});

test('memory fallback refuses large transfers before receiving any bytes', () => {
  for (const size of [16 * 1024 * 1024 + 1, 100 * 1024 * 1024]) {
    assert.throws(() => open(size), /storage-memory-limit/);
  }
});
