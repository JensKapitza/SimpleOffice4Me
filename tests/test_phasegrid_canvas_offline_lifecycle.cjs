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
function harness(unpack, language = 'de') {
  const handlers = {}, live = new Set(), revoked = [], blobs = new Map();
  let next = 0;
  const input = {files: [], disabled: false, value: 'selected', addEventListener: (n, fn) => { handlers[n] = fn; }};
  const element = () => ({children: [], append(...items) { this.children.push(...items); },
    replaceChildren() { this.children = []; }});
  const results = element(), status = {textContent: ''};
  const elements = {'#canvas-input': input, '#canvas-results': results, '#canvas-state': status};
  runInNewContext(source, {
    document: {documentElement: {lang: language}, querySelector: id => elements[id], createElement: element},
    window: {addEventListener: (n, fn) => { handlers[n] = fn; }},
    URL: {createObjectURL: blob => { const url = 'blob:' + ++next; live.add(url); blobs.set(url, blob); return url; },
      revokeObjectURL: url => { live.delete(url); blobs.delete(url); revoked.push(url); }},
    Blob, Uint8Array, SimpleOfficePhaseGridCanvas: {unpack},
  });
  return {input, results, status, live, revoked, blobs, hide: handlers.pagehide,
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


test('metadata download names cannot collide with original filenames', async () => {
  const originalNames = ['Messgröße', 'Messgro\u0308ße.metadata', 'MESSGRÖẞE.metadata-2'];
  // Use two distinct colliding forms: case and Unicode normalization.
  const entries = [
    entry(originalNames[0]),
    entry(originalNames[1]),
    entry(originalNames[2]),
    {...entry('ohne'), metadata: new Uint8Array(0)},
  ];
  const h = harness(async () => entries);
  await h.select();
  const links = h.results.children.map(li => li.children.filter(child => child.download));
  assert.deepEqual(links.map(links => links[0].download), entries.map(item => item.name));
  const names = links.flat().map(a => a.download);
  assert.equal(links[0][1].download, 'Messgröße.metadata-3');
  assert.equal(new Set(names.map(n => n.normalize('NFC').toLowerCase())).size, names.length);
  assert.equal(links[3].length, 1);
  assert.deepEqual(new Uint8Array(await h.blobs.get(links[0][0].href).arrayBuffer()), entries[0].content);
  assert.deepEqual(new Uint8Array(await h.blobs.get(links[0][1].href).arrayBuffer()), entries[0].metadata);
  h.hide();
  assert.equal(h.blobs.size, 0);
});

test('metadata retains the usual suffix when available', async () => {
  const h = harness(async () => [entry('Messung.csv')]);
  await h.select();
  assert.equal(h.results.children[0].children[2].download, 'Messung.csv.metadata');
});

test('English offline labels do not change original names and cover archive failure', async () => {
  let fail = false;
  const h = harness(async () => {
    if (fail) throw new Error('test archive invalid');
    return [entry('Original für Juli.txt')];
  }, 'en');
  await h.select();
  assert.equal(h.status.textContent, '1 file verified.');
  const saved = h.results.children[0].children;
  assert.equal(saved[0].textContent, 'Original für Juli.txt');
  assert.equal(saved[0].download, 'Original für Juli.txt');
  assert.equal(saved[2].textContent, 'Save metadata');
  fail = true;
  await h.select();
  assert.equal(h.status.textContent, 'Invalid or damaged archive. No files were exported.');
  assert.equal(h.results.children.length, 0);
  assert.equal(h.live.size, 0);
});
