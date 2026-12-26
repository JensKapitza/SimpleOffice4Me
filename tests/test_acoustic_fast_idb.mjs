import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  const hexId =');
const end = source.indexOf('\n  function listenFast', start);
assert.ok(start >= 0 && end > start);
const sinkSource = source.slice(start, end);
const digest = bytes => createHash('sha256').update(bytes).digest();
const flush = () => new Promise(resolve => setImmediate(resolve));

function harness({memory = false} = {}) {
  const data = new Map(), events = [];
  let sequence = 0, queue = Promise.resolve(), gate = null;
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
    }};
    queueMicrotask(() => request.onsuccess());
    return request;
  }};
  const context = {
    navigator: {}, window: {indexedDB: memory ? undefined : indexedDB}, indexedDB, Blob, Uint8Array,
    crypto: {getRandomValues(bytes) { return bytes.fill(++sequence); }},
    IDBKeyRange: {bound(lower, upper) { return {lower, upper}; }},
    fast: {Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(bytes) { this.hash.update(bytes); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: Uint8Array.of(1), count: 2},
  };
  const open = () => vm.runInNewContext(sinkSource + '\nopenSink(meta);', {...context});
  return {data, events, open, pauseWrite() {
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

test('memory fallback releases partial bytes and rejects reads and writes after close', async () => {
  const sink = await harness({memory: true}).open();
  assert.equal(sink.kind, 'memory');
  await sink.write(0, Uint8Array.of(1));
  const blob = await sink.toBlob('application/octet-stream');
  await sink.close();
  await sink.close();
  await assert.rejects(sink.write(1, Uint8Array.of(2)), /storage-closed/);
  await assert.rejects(sink.toBlob('application/octet-stream'), /storage-closed/);
  await assert.rejects(sink.verify(new Uint8Array(32)), /storage-closed/);
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), Uint8Array.of(1));
});
