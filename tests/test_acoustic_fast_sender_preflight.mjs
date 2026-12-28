import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  async function sendFast(');
const end = source.indexOf('    const session = fast.createSession(', start);
assert.ok(start >= 0 && end > start);
// Execute the actual preflight; the sentinel marks entry into the encoder path.
const preflight = source.slice(start, end) + '    return hash;\n  }';

function fixture() {
  const op = {}, timers = new Map(), results = [];
  let release, reject, next = 0;
  const pending = new Promise((resolve, fail) => { release = resolve; reject = fail; });
  const box = {
    active: op, status: {}, msg: (_de, en) => en,
    hashFile: () => pending,
    setTimeout(fn, delay) { const id = ++next; timers.set(id, {fn, delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    finish(candidate, result) {
      if (box.active !== candidate) return;
      box.active = null;
      timers.delete(candidate.deadline);
      results.push(result);
    },
  };
  const run = vm.runInNewContext(preflight + '\nsendFast;', box);
  return {op, timers, results, release, reject, run: () => run(op, {}, 'qpsk'),
    stop: () => box.finish(op, 'Stopped.')};
}

test('fast sender bounds stalled file hashing and never enters encoder after timeout', async () => {
  const f = fixture(), pending = f.run();
  const timer = f.timers.get(f.op.deadline);
  assert.equal(timer?.delay, 15 * 60 * 1000);
  timer.fn();
  assert.match(f.results[0], /verification timed out/i);
  f.release(new Uint8Array(32));
  assert.equal(await pending, undefined);
  assert.equal(f.timers.size, 0);
});

test('successful hashing clears preflight deadline before entering encoder', async () => {
  const f = fixture(), pending = f.run(), hash = new Uint8Array(32);
  assert.equal(f.timers.size, 1);
  f.release(hash);
  assert.equal(await pending, hash);
  assert.equal(f.timers.size, 0);
  assert.deepEqual(f.results, []);
});

test('stop while hashing prevents a late encoder start', async () => {
  const f = fixture(), pending = f.run();
  f.stop();
  f.release(new Uint8Array(32));
  assert.equal(await pending, undefined);
  assert.deepEqual(f.results, ['Stopped.']);
  assert.equal(f.timers.size, 0);
});

test('hash read rejection remains visible to the send handler', async () => {
  const f = fixture(), pending = f.run();
  f.reject(Error('file-read'));
  await assert.rejects(pending, /file-read/);
  // The enclosing send handler calls finish via failure on rejection.
  f.stop();
  assert.equal(f.timers.size, 0);
});
