import assert from 'node:assert/strict';
import test from 'node:test';
import codec from '../static/js/acoustic_media_fast.js';

// Construct wire metadata independently of the sender to exercise malformed inputs.
function metadata(size = 1800, mode = 0) {
  const bytes = new Uint8Array(codec.CHUNK);
  const view = new DataView(bytes.buffer);
  const hash = Uint8Array.from({length: 32}, (_, i) => i + 1);
  bytes.set(hash.subarray(0, 8));
  view.setUint32(12, size);
  view.setUint32(16, Math.ceil((size + codec.META_FAST) / codec.CHUNK));
  bytes[20] = mode;
  bytes.set(hash, 24);
  return bytes;
}

test('metadata accepts both supported modes and exact session digest prefix', () => {
  for (const [mode, name] of [[0, 'qpsk'], [1, 'qam16']]) {
    const meta = codec.parseMeta(metadata(1800, mode));
    assert.equal(meta.mode, name);
    assert.equal(meta.count, 2);
    assert.deepEqual(meta.id, meta.hash.subarray(0, 8));
  }
});

test('unsupported wire mode cannot masquerade as QPSK', () => {
  for (const mode of [2, 255]) assert.throws(() => codec.parseMeta(metadata(1800, mode)), /format/);
});

test('session identifier must match the advertised digest prefix', () => {
  const bytes = metadata();
  bytes[0] ^= 0x80;
  assert.throws(() => codec.parseMeta(bytes), /format/);
});

test('invalid size and inconsistent count remain rejected', () => {
  for (const size of [0, codec.LIMIT_FAST + 1]) assert.throws(() => codec.parseMeta(metadata(size)), /size/);
  const bytes = metadata();
  new DataView(bytes.buffer).setUint32(16, 1);
  assert.throws(() => codec.parseMeta(bytes), /size/);
});

test('valid boundary size and metadata in a nonzero-offset view remain supported', () => {
  for (const size of [1, codec.LIMIT_FAST]) {
    const bytes = new Uint8Array(codec.CHUNK + 5);
    bytes.set(metadata(size), 5);
    assert.equal(codec.parseMeta(bytes.subarray(5)).size, size);
  }
});
