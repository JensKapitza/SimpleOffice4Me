import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_storage.js', import.meta.url), 'utf8');
const start = source.indexOf('  const hexId =');
const end = source.indexOf('    let db = null, releaseIdb = null;', start);
assert.ok(start >= 0 && end > start);
const code = source.slice(start, end) + '\n  }';
const digest = bytes => createHash('sha256').update(bytes).digest();

function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
}

async function fixture(pauseAt) {
  const bytes = new Uint8Array(2 * 1024 * 1024 + 1).fill(42);
  const file = new Blob([bytes]), entered = deferred(), release = deferred(), events = [];
  const pause = async name => {
    events.push(name);
    if (name === pauseAt) { entered.resolve(); await release.promise; }
  };
  const dir = {
    async getFileHandle() {
      return {
        async createWritable() {
          return {close: () => pause('commit'), abort: () => pause('abort')};
        },
        async getFile() {
          await pause('file');
          return {size: file.size, slice(start, end) {
            return {async arrayBuffer() {
              await pause('read-' + start);
              return file.slice(start, end).arrayBuffer();
            }};
          }};
        },
      };
    },
    removeEntry: () => pause('remove'),
  };
  const context = {
    navigator: {storage: {getDirectory: async () => dir}},
    crypto: {getRandomValues: value => value.fill(1)}, Blob, Uint8Array,
    fast: {Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(value) { this.hash.update(value); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: new Uint8Array(8), size: bytes.length},
  };
  const sink = await vm.runInNewContext(code + '\nopenSink(meta);', context);
  assert.equal(sink.kind, 'opfs');
  return {sink, hash: digest(bytes), entered, release, events};
}

for (const [point, expected] of [
  ['commit', ['commit', 'remove']],
  ['file', ['commit', 'file', 'remove']],
  ['read-0', ['commit', 'file', 'read-0', 'remove']],
]) {
  test('OPFS stop during ' + point + ' skips further reads and releases storage', async () => {
    const {sink, hash, entered, release, events} = await fixture(point);
    const verification = sink.verify(hash);
    await entered.promise;
    const closing = sink.close();
    release.resolve();
    assert.equal(await verification, false);
    await closing;
    assert.deepEqual(events, expected);
    await assert.rejects(sink.toBlob('application/octet-stream'), /storage-closed/);
    await sink.close();
    assert.deepEqual(events, expected);
  });
}

test('OPFS stop before queued verification aborts without committing', async () => {
  const {sink, hash, events} = await fixture();
  const verification = sink.verify(hash);
  const closing = sink.close();
  assert.equal(await verification, false);
  await closing;
  assert.deepEqual(events, ['abort', 'remove']);
});

test('OPFS uninterrupted verification still checks all slices', async () => {
  const {sink, hash, events} = await fixture();
  assert.equal(await sink.verify(hash), true);
  await sink.close();
  assert.deepEqual(events, ['commit', 'file', 'read-0', 'read-1048576', 'read-2097152', 'remove']);
});
