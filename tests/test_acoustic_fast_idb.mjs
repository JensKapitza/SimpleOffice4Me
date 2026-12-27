import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_storage.js', import.meta.url), 'utf8');
const start = source.indexOf('  const hexId =');
const end = source.indexOf('\n  window.AcousticMediaStorage', start);
assert.ok(start >= 0 && end > start);
const sinkSource = source.slice(start, end);
const digest = bytes => createHash('sha256').update(bytes).digest();
const flush = () => new Promise(resolve => setImmediate(resolve));

function harness({memory = false, blocked = false} = {}) {
  const data = new Map(), events = [];
  let sequence = 0, queue = Promise.resolve(), gate = null, openRequest;
  const indexedDB = {open() {
    const request = {result: {
      transaction() {
        const tx = {objectStore() {
          function run(kind, action) {
            const req = {};
            queue = queue.then(async () => {
              events.push(kind + ':request');
              req.result = action();
              req.onsuccess?.();
              if (kind === 'put' && gate) await gate;
              events.push(kind + ':commit');
              tx.oncomplete?.();
            });
            return req;
          }
          return {
            put(value, key) { return run('put', () => data.set(key, value)); },
            get(key) { return run('get', () => data.get(key)); },
            delete(range) { return run('delete', () => {
              for (const key of data.keys()) if (key >= range.lower && key <= range.upper) data.delete(key);
            }); },
          };
        }};
        return tx;
      },
      close() { events.push('close'); },
      createObjectStore() { events.push('create-store'); },
    }, transaction: {abort() { events.push('upgrade-abort'); }}};
    openRequest = request;
    queueMicrotask(() => blocked ? request.onblocked?.() : request.onsuccess());
    return request;
  }};
  const context = {
    navigator: {}, window: {indexedDB: memory ? undefined : indexedDB}, indexedDB, Blob, Uint8Array,
    crypto: {getRandomValues(bytes) { return bytes.fill(++sequence); }},
    IDBKeyRange: {bound(lower, upper) { return {lower, upper}; }},
    fast: {CHUNK: 2, META_FAST: 1, Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(bytes) { this.hash.update(bytes); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: Uint8Array.of(1), count: 2, size: 2},
  };
  const open = () => vm.runInNewContext(sinkSource + '\nopenSink(meta);', {...context});
  return {data, events, open, lateSuccess() { openRequest.onsuccess(); },
    lateUpgrade() { openRequest.onupgradeneeded(); }, pauseWrite() {
    let release;
    gate = new Promise(resolve => { release = resolve; });
    return () => { release(); gate = null; };
  }};
}

test('IndexedDB cleanup isolates two receptions of the same session and keeps the verified blob readable', async () => {
  const h = harness();
  const first = await h.open(), second = await h.open();
  assert.equal(first.kind, 'idb');
  assert.equal(second.kind, 'idb');
  await first.write(0, Uint8Array.of(1));
  await first.write(1, Uint8Array.of(2));
  await second.write(0, Uint8Array.of(3));
  await second.write(1, Uint8Array.of(4));
  assert.equal(await first.verify(digest(Uint8Array.of(1, 2))), true);
  const blob = await first.toBlob('application/octet-stream');
  await first.close();
  await first.close();
  assert.equal(h.data.size, 2);
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), Uint8Array.of(1, 2));
  assert.equal(await second.verify(digest(Uint8Array.of(3, 4))), true);
  await assert.rejects(first.write(0, Uint8Array.of(9)), /storage-closed/);
  await second.close();
  assert.equal(h.data.size, 0);
  assert.equal(h.events.filter(event => event === 'close').length, 2);
  assert.equal(h.events.filter(event => event === 'delete:commit').length, 2);
});

test('IndexedDB stop during a write waits for its commit and then removes the temporary chunks', async () => {
  const h = harness();
  const sink = await h.open();
  const release = h.pauseWrite();
  let completed = false;
  const pending = sink.write(0, Uint8Array.of(1)).then(() => { completed = true; });
  try {
    await flush();
    const closing = sink.close();
    await flush();
    assert.equal(completed, false);
    assert.equal(h.events.includes('close'), false);
    release();
    await pending;
    await closing;
    assert.deepEqual(h.events, ['put:request', 'put:commit', 'delete:request', 'delete:commit', 'close']);
    assert.equal(h.data.size, 0);
  } finally { release(); }
});

test('IndexedDB digest failure can be closed without retaining any received chunks', async () => {
  const h = harness();
  const sink = await h.open();
  await sink.write(0, Uint8Array.of(1));
  await sink.write(1, Uint8Array.of(2));
  assert.equal(await sink.verify(new Uint8Array(32)), false);
  await sink.close();
  assert.equal(h.data.size, 0);
});

test('memory fallback requires verification and rejects reads and writes after close', async () => {
  const sink = await harness({memory: true}).open();
  assert.equal(sink.kind, 'memory');
  await sink.write(0, Uint8Array.of(1));
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  await sink.write(1, Uint8Array.of(2));
  assert.equal(await sink.verify(digest(Uint8Array.of(1, 2))), true);
  const blob = await sink.toBlob('application/octet-stream');
  await sink.close();
  await sink.close();
  await assert.rejects(sink.write(1, Uint8Array.of(2)), /storage-closed/);
  await assert.rejects(sink.toBlob('application/octet-stream'), /storage-closed/);
  await assert.rejects(sink.verify(new Uint8Array(32)), /storage-closed/);
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), Uint8Array.of(1, 2));
});

test('IndexedDB rejects short and oversized stored blocks even with a matching digest', async () => {
  for (const [first, last] of [[[], [1, 2]], [[1, 2], []], [[1], [2, 3]]]) {
    const h = harness(), sink = await h.open();
    await sink.write(0, Uint8Array.from(first));
    await sink.write(1, Uint8Array.from(last));
    assert.equal(await sink.verify(digest(Uint8Array.from([...first, ...last]))), false);
    await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
    await sink.close();
    assert.equal(h.data.size, 0);
  }
});

test('IndexedDB missing blocks fail verification without exposing a partial result', async () => {
  const h = harness(), sink = await h.open();
  await sink.write(0, Uint8Array.of(1));
  assert.equal(await sink.verify(digest(Uint8Array.of(1, 2))), false);
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  await sink.close();
  assert.equal(h.data.size, 0);
});

test('IndexedDB download contains the checked snapshot even if storage changes', async () => {
  const h = harness(), sink = await h.open();
  await sink.write(0, Uint8Array.of(1));
  await sink.write(1, Uint8Array.of(2));
  assert.equal(await sink.verify(digest(Uint8Array.of(1, 2))), true);
  h.data.set([...h.data.keys()].at(-1), Uint8Array.of(9));
  const blob = await sink.toBlob('application/octet-stream');
  assert.equal(blob.type, 'application/octet-stream');
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), Uint8Array.of(1, 2));
  assert.equal(h.events.filter(event => event === 'get:request').length, 2);
  await sink.close();
});

test('IndexedDB download requires verification and a write invalidates the snapshot', async () => {
  const h = harness(), sink = await h.open();
  await sink.write(0, Uint8Array.of(1));
  await sink.write(1, Uint8Array.of(2));
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  assert.equal(await sink.verify(digest(Uint8Array.of(1, 2))), true);
  await sink.write(1, Uint8Array.of(3));
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  assert.equal(await sink.verify(digest(Uint8Array.of(1, 3))), true);
  assert.deepEqual(new Uint8Array(await (await sink.toBlob('application/octet-stream')).arrayBuffer()), Uint8Array.of(1, 3));
  await sink.close();
});

test('IndexedDB write during verification prevents a stale snapshot from being published', async () => {
  const sink = await harness().open();
  await sink.write(0, Uint8Array.of(1));
  await sink.write(1, Uint8Array.of(2));
  const checking = sink.verify(digest(Uint8Array.of(1, 2)));
  const writing = sink.write(0, Uint8Array.of(3));
  await writing;
  assert.equal(await checking, false);
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  assert.equal(await sink.verify(digest(Uint8Array.of(3, 2))), true);
  assert.deepEqual(new Uint8Array(await (await sink.toBlob('application/octet-stream')).arrayBuffer()), Uint8Array.of(3, 2));
  await sink.close();
});

test('a later IndexedDB verification attempt supersedes an earlier one', async () => {
  const sink = await harness().open();
  await sink.write(0, Uint8Array.of(1));
  await sink.write(1, Uint8Array.of(2));
  const first = sink.verify(digest(Uint8Array.of(1, 2)));
  const second = sink.verify(new Uint8Array(32));
  assert.equal(await first, false);
  assert.equal(await second, false);
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  await sink.close();
});

test('blocked IndexedDB open falls back to memory without waiting for another tab', async () => {
  const h = harness({blocked: true});
  const sink = await Promise.race([h.open(), flush().then(() => null)]);
  assert.equal(sink?.kind, 'memory');
  await sink.write(0, Uint8Array.of(1));
  await sink.write(1, Uint8Array.of(2));
  assert.equal(await sink.verify(digest(Uint8Array.of(1, 2))), true);
  assert.deepEqual(new Uint8Array(await (await sink.toBlob('application/octet-stream')).arrayBuffer()), Uint8Array.of(1, 2));
  await sink.close();
});

test('late success of an abandoned IndexedDB open closes the unused connection', async () => {
  const h = harness({blocked: true});
  const opening = h.open();
  await flush();
  h.lateSuccess();
  const sink = await opening;
  assert.equal(sink.kind, 'memory');
  assert.deepEqual(h.events, ['close']);
  await sink.close();
});

test('late upgrade of an abandoned IndexedDB open is aborted without creating a store', async () => {
  const h = harness({blocked: true});
  const opening = h.open();
  await flush();
  h.lateUpgrade();
  assert.deepEqual(h.events, ['upgrade-abort']);
  const sink = await opening;
  await sink.close();
});
