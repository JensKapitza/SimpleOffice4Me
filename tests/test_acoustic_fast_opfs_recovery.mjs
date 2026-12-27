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
const stale = 'acoustic-fast-v2-' + '00'.repeat(8) + '-' + 'aa'.repeat(16) + '.bin';
const legacy = stale.replace('v2-', '');
const foreign = stale + '.backup';
const folder = stale.replace('aa', 'bb');

function fixture({withLocks = true, failOpen = false, failRemove = false} = {}) {
  const bytes = Uint8Array.of(1, 2, 3), files = new Map([
    [stale, 'file'], [legacy, 'file'], [foreign, 'file'], [folder, 'directory'],
  ]);
  let sequence = 0, shared = 0, exclusive = false;
  const locks = {async request(_name, options, callback) {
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
  const dir = {
    async *entries() { for (const [name, kind] of files) yield [name, {kind}]; },
    async getFileHandle(name) {
      files.set(name, 'file');
      return {
        async createWritable() {
          if (failOpen) throw Error('open failed');
          return {async close() {}, async abort() {}};
        },
        async getFile() { return new Blob([bytes]); },
      };
    },
    async removeEntry(name) {
      if (failRemove && name === stale) throw Error('remove failed');
      assert.ok(files.delete(name));
    },
  };
  const context = {
    navigator: {storage: {async getDirectory() { return dir; }}, locks: withLocks ? locks : undefined},
    crypto: {getRandomValues(value) { return value.fill(++sequence); }},
    Blob, Uint8Array, console: {warn() {}}, fast: {Sha256: class {
      constructor() { this.hash = createHash('sha256'); }
      update(data) { this.hash.update(data); }
      digest() { return this.hash.digest(); }
    }},
    meta: {id: new Uint8Array(8), size: bytes.length},
  };
  const open = () => vm.runInNewContext(opfs + '\nopenSink(meta);', {...context});
  return {open, files, shared: () => shared, hash: createHash('sha256').update(bytes).digest()};
}

test('idle recovery removes only managed stale regular files', async () => {
  const h = fixture(), sink = await h.open();
  assert.equal(sink.kind, 'opfs');
  assert.equal(h.files.has(stale), false);
  for (const name of [legacy, foreign, folder]) assert.equal(h.files.has(name), true);
  assert.equal(h.shared(), 1);
  await sink.close();
  assert.equal(h.shared(), 0);
  assert.equal(h.files.size, 3);
});

test('a retained verified result and concurrent reception survive another opener', async () => {
  const h = fixture(), first = await h.open();
  assert.equal(await first.verify(h.hash), true);
  const second = await h.open();
  assert.equal(h.shared(), 2);
  assert.equal(h.files.size, 5);
  assert.equal((await first.toBlob('application/octet-stream')).size, 3);
  await second.close();
  assert.equal(h.shared(), 1);
  await first.close();
  assert.equal(h.shared(), 0);
  assert.equal(h.files.size, 3);
});

test('without Web Locks no managed or legacy entry is swept', async () => {
  const h = fixture({withLocks: false}), sink = await h.open();
  assert.equal(h.files.has(stale), true);
  assert.equal(h.files.has(legacy), true);
  assert.equal(h.files.size, 5);
  await sink.close();
  assert.equal(h.files.size, 4);
});

test('failed writable creation releases the recovery lease', async () => {
  const h = fixture({failOpen: true});
  assert.equal(await h.open(), undefined);
  assert.equal(h.shared(), 0);
  assert.equal(h.files.size, 3);
});

test('a failed stale deletion does not prevent receiving or releasing a lease', async () => {
  const h = fixture({failRemove: true}), sink = await h.open();
  assert.equal(sink.kind, 'opfs');
  assert.equal(h.files.has(stale), true);
  assert.equal(h.shared(), 1);
  await sink.close();
  assert.equal(h.shared(), 0);
});
