const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');

const source = readFileSync(join(__dirname, '../static/js/phasegrid_canvas_offline.js'), 'utf8');
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return {promise, resolve, reject};
};
const entry = name => ({name, content: Uint8Array.of(1), metadata: Uint8Array.of(2)});
function harness(unpack) {
  const handlers = {}, live = new Set(), revoked = [];
  let next = 0;
  const input = {files: [], disabled: false, value: 'selected', addEventListener: (n, fn) => { handlers[n] = fn; }};
  const element = () => ({children: [], append(...items) { this.children.push(...items); },
    replaceChildren() { this.children = []; }});
  const results = element(), status = {textContent: ''};
  const elements = {'#canvas-input': input, '#canvas-results': results, '#canvas-state': status};
  runInNewContext(source, {
    document: {querySelector: id => elements[id], createElement: element},
    window: {addEventListener: (n, fn) => { handlers[n] = fn; }},
    URL: {createObjectURL: () => { const url = 'blob:' + ++next; live.add(url); return url; },
      revokeObjectURL: url => { live.delete(url); revoked.push(url); }},
    Blob, Uint8Array, SimpleOfficePhaseGridCanvas: {unpack},
  });
  return {input, results, status, live, revoked, hide: handlers.pagehide,
    select(read = Promise.resolve(new ArrayBuffer(1))) {
      input.files = [{size: 1, arrayBuffer: () => read}];
      input.value = 'selected';
      return handlers.change();
    }};
}

test('pagehide invalidates a pending file read before decoding', async () => {
  const pending = deferred();
  let calls = 0;
  const h = harness(async () => { calls++; return [entry('old')]; });
  const operation = h.select(pending.promise);
  h.hide();
  pending.resolve(new ArrayBuffer(1));
  await operation;
  assert.equal(calls, 0);
  assert.equal(h.input.disabled, false);
  assert.equal(h.input.value, '');
  assert.equal(h.status.textContent, '');
  assert.equal(h.live.size, 0);
});

for (const rejects of [false, true]) {
  test(`stale ${rejects ? 'failure' : 'success'} cannot affect the new selection`, async () => {
    const old = deferred(), current = deferred();
    const oldStarted = deferred(), currentStarted = deferred();
    let calls = 0;
    const h = harness(() => {
      const first = ++calls === 1;
      (first ? oldStarted : currentStarted).resolve();
      return (first ? old : current).promise;
    });
    const first = h.select();
    await oldStarted.promise;
    h.hide();
    const second = h.select();
    await currentStarted.promise;
    if (rejects) old.reject(new Error('old')); else old.resolve([entry('old')]);
    await first;
    assert.equal(h.input.disabled, true);
    assert.equal(h.status.textContent, 'Archiv wird geprüft …');
    assert.equal(h.results.children.length, 0);
    assert.equal(h.live.size, 0);
    current.resolve([entry('new')]);
    await second;
    assert.equal(h.input.disabled, false);
    assert.equal(h.results.children[0].children[0].download, 'new');
    assert.equal(h.live.size, 2);
    h.hide();
    assert.equal(h.live.size, 0);
    assert.equal(h.revoked.length, 2);
    assert.equal(h.results.children.length, 0);
    assert.equal(h.status.textContent, '');
  });
}
