import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_storage.js', import.meta.url), 'utf8');
const start = source.indexOf('  const hexId =');
const marker = '    } catch { /* Fall through to IndexedDB. */';
const end = source.indexOf(marker, start);
assert.ok(start >= 0 && end > start);
const opfs = source.slice(start, source.indexOf('\n    try {', end) < 0 ? source.lastIndexOf('\n  }') : source.indexOf('\n    try {', end)) + '\n  }';
const digest = bytes => createHash('sha256').update(bytes).digest();

function harness({size = 3, failClose = false, failOpen = false, readDelta = 0} = {}) {
  const bytes = Uint8Array.of(1, 2, 3), files = new Map(), events = [];
  let sequence = 0, releaseWrite = null;
  const dir = {
    async getFileHandle(name) {
      if (!files.has(name)) files.set(name, {bytes: bytes.slice()});
      const entry = files.get(name);
      return {
        async createWritable() {
          if (failOpen) throw Error('open failed');
          return {
            async write({data}) {
              events.push('write-start');
              if (releaseWrite) await releaseWrite.promise;
              entry.bytes = data.slice();
              events.push('write-end');
            },
            async close() { events.push('commit'); if (failClose) throw Error('commit failed'); },
            async abort() { events.push('abort'); },
          };
        },
        async getFile() {
          events.push('read');
          const file = new Blob([entry.bytes]);
          if (readDelta) file.slice = (start, end) => {
            const data = entry.bytes.subarray(start, end);
            const malformed = new Uint8Array(data.length + readDelta);
            malformed.set(data.subarray(0, malformed.length));
            return new Blob([malformed]);
          };
          return file;
        },
      };
    },
    async removeEntry(name) { events.push('remove'); assert.ok(files.delete(name)); },
  };
  const context = {
    navigator: {storage: {async getDirectory() { return dir; }}},
    crypto: {getRandomValues(value) { return value.fill(++sequence); }},
    Blob, Uint8Array, fast: {Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(data) { this.hash.update(data); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: Uint8Array.of(1), size},
  };
  const open = () => vm.runInNewContext(opfs + '\nopenSink(meta);', {...context});
  return {open, files, events, hash: digest(bytes), pauseWrite() {
    let release;
    releaseWrite = {promise: new Promise(resolve => { release = resolve; })};
    return () => { release(); releaseWrite = null; };
  }};
}

test('stopping an unverified OPFS transfer aborts and removes its file once', async () => {
  const h = harness(), sink = await h.open();
  assert.equal(sink.kind, 'opfs');
  await sink.close();
  await sink.close();
  assert.deepEqual(h.events, ['abort', 'remove']);
  assert.equal(h.files.size, 0);
  await assert.rejects(sink.write(0, Uint8Array.of(9), 0), /storage-closed/);
});

test('failed OPFS commit never verifies older bytes and removes its entry', async () => {
  const h = harness({failClose: true}), sink = await h.open();
  await assert.rejects(sink.verify(h.hash), /commit failed/);
  assert.equal(h.events.includes('read'), false);
  await sink.close();
  assert.equal(h.files.size, 0);
});

test('OPFS file length must match metadata even with a matching digest', async () => {
  for (const size of [2, 4]) {
    const h = harness({size}), sink = await h.open();
    assert.equal(await sink.verify(h.hash), false);
    await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
    await sink.close();
    assert.equal(h.files.size, 0);
  }
});

test('successful verification retains its file until result release', async () => {
  const h = harness(), sink = await h.open();
  assert.equal(await sink.verify(h.hash), true);
  assert.equal((await sink.toBlob('application/octet-stream')).size, 3);
  assert.equal(h.files.size, 1);
  await sink.close();
  assert.deepEqual(h.events, ['commit', 'read', 'remove']);
  assert.equal(h.files.size, 0);
});

test('digest mismatch still rejects an exactly sized file', async () => {
  const h = harness(), sink = await h.open();
  assert.equal(await sink.verify(new Uint8Array(32)), false);
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  await sink.close();
  assert.equal(h.files.size, 0);
});

test('two receptions of the same session own separate OPFS files', async () => {
  const h = harness(), first = await h.open(), second = await h.open();
  assert.equal(h.files.size, 2);
  await first.close();
  assert.equal(h.files.size, 1);
  assert.equal(await second.verify(h.hash), true);
  await second.close();
  assert.equal(h.files.size, 0);
});

test('close waits for an in-flight write before removing the OPFS file', async () => {
  const h = harness(), sink = await h.open(), release = h.pauseWrite();
  try {
    const pending = sink.write(0, Uint8Array.of(9), 0);
    await Promise.resolve();
    const closing = sink.close();
    await Promise.resolve();
    assert.deepEqual(h.events, ['write-start']);
    release();
    await pending;
    await closing;
    assert.deepEqual(h.events, ['write-start', 'write-end', 'abort', 'remove']);
  } finally { release(); }
});

test('failed writable creation removes the newly allocated OPFS entry', async () => {
  const h = harness({failOpen: true});
  assert.equal(await h.open(), undefined);
  assert.equal(h.files.size, 0);
});

test('OPFS snapshots a block before the queued write begins', async () => {
  const h = harness(), sink = await h.open();
  const input = Uint8Array.of(1, 2, 3);
  const pending = sink.write(0, input, 0);
  input.fill(9);
  await pending;
  assert.equal(await sink.verify(h.hash), true);
  assert.deepEqual(new Uint8Array(await (await sink.toBlob('application/octet-stream')).arrayBuffer()), Uint8Array.of(1, 2, 3));
  await sink.close();
});

test('OPFS snapshots a queued subarray while an earlier write is pending', async () => {
  const h = harness(), sink = await h.open(), release = h.pauseWrite();
  try {
    const first = sink.write(0, Uint8Array.of(7, 8, 9), 0);
    await Promise.resolve();
    const input = Uint8Array.of(0, 1, 2, 3, 0);
    const second = sink.write(0, input.subarray(1, 4), 0);
    input.fill(9);
    release();
    await Promise.all([first, second]);
    assert.equal(await sink.verify(h.hash), true);
    await sink.close();
  } finally { release(); }
});

for (const [label, delta, observed] of [
  ['short', -1, Uint8Array.of(1, 2)], ['long', 1, Uint8Array.of(1, 2, 3, 0)],
]) {
  test('OPFS rejects a ' + label + ' verification read even with its matching digest', async () => {
    const h = harness({readDelta: delta}), sink = await h.open();
    try {
      assert.equal(await sink.verify(digest(observed)), false);
      await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
    } finally { await sink.close(); }
    assert.equal(h.files.size, 0);
  });
}
