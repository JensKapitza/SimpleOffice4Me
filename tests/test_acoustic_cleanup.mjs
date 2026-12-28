import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  function finish('), end = source.indexOf('  function begin(', start);
assert.ok(start >= 0 && end > start);
const code = source.slice(start, end);

function fixture(fault) {
  const calls = [], status = {}, assembly = {};
  const step = name => {
    calls.push(name);
    if (name === fault) throw Error('synthetic cleanup fault');
  };
  const node = name => ({disconnect() { step(name); }});
  const track = name => ({removeEventListener() { step(name + '-listener'); }, stop() { step(name); }});
  const source = name => ({...node(name + '-disconnect'), onended() {}, stop() { step(name + '-stop'); }});
  const first = source('first'), second = source('second');
  const op = {processor: {...node('processor'), onaudioprocess() {}}, input: node('input'), silent: node('silent'),
    sources: new Set([first, second]), trackEnded() {}, stream: {getTracks: () => [track('track1'), track('track2')]},
    sink: {close() { step('sink'); return Promise.resolve(); }}, ctx: {state: 'running', close() { step('context'); return Promise.resolve(); }}, assembly};
  const box = {active: op, status, clearTimeout() { step('timeout'); }, clearInterval() { step('interval'); },
    storePartial(value) { assert.equal(value, assembly); step('partial'); }, update() { step('update'); }, console: {warn() {}}};
  const finish = vm.runInNewContext(code + '\nfinish;', box);
  return {calls, status, op, first, second, box, finish};
}

for (const fault of [null, 'processor', 'first-disconnect', 'track1-listener', 'track1', 'sink', 'context']) {
  test('cleanup completes after ' + (fault || 'no fault'), () => {
    const f = fixture(fault);
    assert.doesNotThrow(() => f.finish(f.op, 'ended', true));
    assert.deepEqual(f.calls, ['timeout', 'interval', 'processor', 'input', 'silent', 'first-stop', 'first-disconnect',
      'second-stop', 'second-disconnect', 'track1-listener', 'track1', 'track2-listener', 'track2', 'sink', 'context', 'partial', 'update']);
    assert.equal(f.box.active, null);
    assert.equal(f.status.textContent, 'ended');
    assert.equal(f.op.sources.size, 0);
    assert.equal(f.op.processor.onaudioprocess, null);
    assert.equal(f.first.onended, null);
    assert.equal(f.second.onended, null);
    f.finish(f.op, 'stale', false);
    assert.equal(f.status.textContent, 'ended');
    assert.equal(f.calls.length, 17);
  });
}

for (const target of ['sink', 'ctx']) {
  test('rejected asynchronous cleanup of ' + target + ' cannot restore stale UI', async () => {
    const f = fixture(null);
    const original = f.op[target].close;
    f.op[target].close = () => {
      original();
      return Promise.reject(Error('synthetic async cleanup fault'));
    };
    const warnings = [];
    f.box.console.warn = message => warnings.push(message);
    f.finish(f.op, 'ended', true);
    assert.equal(f.box.active, null);
    assert.equal(f.status.textContent, 'ended');
    assert.deepEqual(f.calls.slice(-4), ['sink', 'context', 'partial', 'update']);
    // Model a new transfer before the old close rejection is delivered.
    f.box.active = {sources: new Set()};
    f.status.textContent = 'new transfer';
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(f.status.textContent, 'new transfer');
    assert.notEqual(f.box.active, null);
    assert.equal(f.calls.length, 17);
    assert.deepEqual(warnings, target === 'sink' ? ['Acoustic media temporary storage could not be removed.'] : []);
  });
}
