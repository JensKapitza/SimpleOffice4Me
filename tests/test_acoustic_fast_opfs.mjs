import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  const hexId =');
const marker = '    } catch { /* Fall through to IndexedDB. */ }';
const end = source.indexOf(marker, start);
assert.ok(start >= 0 && end > start);
const opfs = source.slice(start, end + marker.length) + '\n  }';
const digest = bytes => createHash('sha256').update(bytes).digest();

async function harness({size = 3, failClose = false} = {}) {
  const bytes = Uint8Array.of(1, 2, 3);
  const calls = {close: 0, abort: 0, read: 0};
  const writable = {
    async write() {},
    async close() { calls.close++; if (failClose) throw Error('commit failed'); },
    async abort() { calls.abort++; },
  };
  const handle = {
    async createWritable() { return writable; },
    async getFile() { calls.read++; return new Blob([bytes]); },
  };
  const context = {
    navigator: {storage: {async getDirectory() { return {async getFileHandle() { return handle; }}; }}},
    Blob, Uint8Array, fast: {Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(data) { this.hash.update(data); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: Uint8Array.of(1), size},
  };
  const sink = await vm.runInNewContext(opfs + '\nopenSink(meta);', context);
  assert.equal(sink.kind, 'opfs');
  return {sink, calls, hash: digest(bytes)};
}

test('stopping an unverified OPFS transfer aborts rather than commits', async () => {
  const {sink, calls} = await harness();
  await sink.close();
  await sink.close();
  assert.deepEqual(calls, {close: 0, abort: 1, read: 0});
});

test('failed OPFS commit never verifies an older file with a matching digest', async () => {
  const {sink, calls, hash} = await harness({failClose: true});
  await assert.rejects(sink.verify(hash), /commit failed/);
  assert.equal(calls.read, 0);
});

test('OPFS file length must match metadata even with a matching digest', async () => {
  for (const size of [2, 4]) {
    const {sink, hash} = await harness({size});
    assert.equal(await sink.verify(hash), false);
  }
});

test('successful verification commits once and later cleanup is harmless', async () => {
  const {sink, calls, hash} = await harness();
  assert.equal(await sink.verify(hash), true);
  assert.equal((await sink.toBlob('application/octet-stream')).size, 3);
  await sink.close();
  assert.deepEqual(calls, {close: 1, abort: 0, read: 2});
});

test('digest mismatch still rejects an exactly sized file', async () => {
  const {sink} = await harness();
  assert.equal(await sink.verify(new Uint8Array(32)), false);
});
