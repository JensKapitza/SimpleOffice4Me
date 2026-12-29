import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(process.env.LEASE_SOURCE || new URL('../static/js/acoustic_media_storage.js', import.meta.url), 'utf8');
const start = source.indexOf('async function acquireStorageLease(');
const end = source.indexOf('\n  async function acquireOpfsLease', start);
const leaseSource = end < 0 ? source.slice(start) : source.slice(start, end);
assert.ok(start >= 0);
const flush = () => new Promise(resolve => setImmediate(resolve));
function lease(locks, sweep = () => {}) {
  return vm.runInNewContext(leaseSource + '\nacquireStorageLease("test", sweep);', {navigator: {locks}, sweep});
}

test('busy recovery lease uses the unmanaged fallback without waiting', async () => {
  const calls = [];
  const locks = {request(key, options, callback) {
    calls.push(options);
    if (!options.ifAvailable) return new Promise(() => {});
    return Promise.resolve(callback(null));
  }};
  const result = await Promise.race([lease(locks), flush().then(() => 'waiting')]);
  assert.equal(result, null);
  assert.equal(calls.length, 2);
});

test('shared lease is retained until explicit release', async () => {
  let released = false, swept = false;
  const locks = {request(key, options, callback) {
    if (options.mode !== 'shared') return Promise.resolve(callback({}));
    return Promise.resolve(callback({})).then(() => { released = true; });
  }};
  const release = await lease(locks, () => { swept = true; });
  assert.equal(typeof release, 'function');
  assert.equal(swept, true);
  assert.equal(released, false);
  await release();
  assert.equal(released, true);
});

test('failed shared lease request uses the unmanaged fallback', async () => {
  const locks = {request(key, options, callback) {
    if (options.mode === 'shared') return Promise.reject(Error('denied'));
    return Promise.resolve(callback(null));
  }};
  assert.equal(await lease(locks), null);
});
