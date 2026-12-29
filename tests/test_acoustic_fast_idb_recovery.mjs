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
const managed = 'acoustic-fast-idb-v2:';
const stale = managed + '01'.repeat(8) + ':' + 'aa'.repeat(16) + ':0';
const legacy = 'acoustic-fast-' + '01'.repeat(8) + ':' + 'aa'.repeat(16) + ':0';
const foreign = 'unrelated:0';

function harness({withLocks = true, failSweep = false, failClose = false, failLock = false} = {}) {
  const data = new Map([[stale, Uint8Array.of(9)], [legacy, Uint8Array.of(8)], [foreign, Uint8Array.of(7)]]);
  let shared = 0, exclusive = false, sequence = 0, closed = 0, queue = Promise.resolve();
  const locks = {async request(name, options, callback) {
    assert.equal(name, 'acoustic-fast-idb-v2');
    if (failLock) throw Error('lock denied');
    if (options.mode !== 'shared' && options.ifAvailable) {
      if (shared || exclusive) return callback(null);
      exclusive = true;
      try { return await callback({}); } finally { exclusive = false; }
    }
    assert.equal(options.mode, 'shared');
    assert.equal(exclusive, false);
    shared++;
    try { return await callback({}); } finally { shared--; }
  }};
  const indexedDB = {open() {
    const request = {result: {
      transaction() {
        const tx = {objectStore() {
          const run = (action, abort = false) => {
            const req = {};
            queue = queue.then(() => {
              if (abort) { tx.error = Error('delete failed'); tx.onabort(); return; }
              req.result = action();
              tx.oncomplete();
            });
            return req;
          };
          return {
            put(value, key) { return run(() => data.set(key, value)); },
            get(key) { return run(() => data.get(key)); },
            delete(range) {
              return run(() => {
                for (const key of data.keys()) if (key >= range.lower && key <= range.upper) data.delete(key);
              }, range.lower === managed ? failSweep : failClose);
            },
          };
        }};
        return tx;
      },
      close() { closed++; },
    }};
    queueMicrotask(() => request.onsuccess());
    return request;
  }};
  const context = {
    navigator: {locks: withLocks ? locks : undefined}, window: {indexedDB}, indexedDB, Blob, Uint8Array,
    crypto: {getRandomValues(bytes) { return bytes.fill(++sequence); }},
    IDBKeyRange: {bound(lower, upper) { return {lower, upper}; }},
    fast: {CHUNK: 2, META_FAST: 1, Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(bytes) { this.hash.update(bytes); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: new Uint8Array(8).fill(1), count: 1, size: 1},
  };
  return {
    data, open: () => vm.runInNewContext(code + '\nopenSink(meta);', {...context}),
    shared: () => shared, closed: () => closed,
  };
}

test('idle IndexedDB recovery removes only the reserved temporary namespace', async () => {
  const h = harness(), sink = await h.open();
  assert.equal(sink.kind, 'idb');
  assert.equal(h.data.has(stale), false);
  assert.equal(h.data.has(legacy), true);
  assert.equal(h.data.has(foreign), true);
  assert.equal(h.shared(), 1);
  await sink.write(0, Uint8Array.of(1));
  assert.equal([...h.data.keys()].filter(key => key.startsWith(managed)).length, 1);
  await sink.close();
  assert.equal(h.shared(), 0);
  assert.equal(h.data.size, 2);
});

test('overlapping IndexedDB receptions preserve the first namespace until cleanup', async () => {
  const h = harness(), first = await h.open();
  await first.write(0, Uint8Array.of(1));
  const second = await h.open();
  await second.write(0, Uint8Array.of(2));
  assert.equal(h.shared(), 2);
  assert.equal(await first.verify(createHash('sha256').update(Uint8Array.of(1)).digest()), true);
  assert.equal(await second.verify(createHash('sha256').update(Uint8Array.of(2)).digest()), true);
  assert.deepEqual(new Uint8Array(await (await first.toBlob('application/octet-stream')).arrayBuffer()), Uint8Array.of(1));
  await first.close();
  assert.equal(h.shared(), 1);
  assert.deepEqual(new Uint8Array(await (await second.toBlob('application/octet-stream')).arrayBuffer()), Uint8Array.of(2));
  await second.close();
  assert.equal(h.shared(), 0);
  assert.equal(h.data.size, 2);
});

test('unsupported or rejected Web Locks retain legacy isolation without sweeping', async () => {
  for (const options of [{withLocks: false}, {failLock: true}]) {
    const h = harness(options), sink = await h.open();
    await sink.write(0, Uint8Array.of(1));
    assert.equal(h.data.has(stale), true);
    assert.equal([...h.data.keys()].filter(key => key.startsWith(managed)).length, 1);
    await sink.close();
    assert.equal(h.data.size, 3);
    assert.equal(h.shared(), 0);
  }
});

test('failed recovery transaction does not prevent receiving or releasing a lease', async () => {
  const h = harness({failSweep: true}), sink = await h.open();
  assert.equal(sink.kind, 'idb');
  assert.equal(h.data.has(stale), true);
  assert.equal(h.shared(), 1);
  await sink.write(0, Uint8Array.of(1));
  await sink.close();
  assert.equal(h.shared(), 0);
  assert.equal(h.closed(), 1);
});

test('failed cleanup still closes the connection and releases the shared lease', async () => {
  const h = harness({failClose: true}), sink = await h.open();
  await sink.write(0, Uint8Array.of(1));
  assert.equal(h.shared(), 1);
  await assert.rejects(sink.close(), /delete failed/);
  assert.equal(h.shared(), 0);
  assert.equal(h.closed(), 1);
});
