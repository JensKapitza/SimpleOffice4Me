const {test} = require('node:test');
const assert = require('node:assert/strict');
const {send, createProgress, folderSelectionProblem, uploadEntryBytes, uploadSelectionProblem} = require('../static/js/documents_import_progress.js');

class FakeRequest extends EventTarget {
  static current;
  upload = new EventTarget();
  headers = {};
  constructor() { super(); FakeRequest.current = this; }
  open(method, url) { this.method = method; this.url = url; }
  setRequestHeader(name, value) { this.headers[name] = value; }
  send(body) { this.body = body; }
  getResponseHeader(name) { return name.toLowerCase() === 'content-type' ? 'application/json' : null; }
  progress(loaded, total, lengthComputable = true) {
    this.upload.dispatchEvent(Object.assign(new Event('progress'), {loaded, total, lengthComputable}));
  }
  respond(status, body, url = this.url) {
    this.status = status; this.responseText = body; this.responseURL = url;
    this.dispatchEvent(new Event('load'));
  }
}

globalThis.location = {href: 'http://localhost/documents/', origin: 'http://localhost'};
globalThis.XMLHttpRequest = FakeRequest;
const options = {method: 'POST', headers: {'X-CSRF-Token': 'synthetic'}, body: {}, errorMessage: 'Upload failed'};

test('measured request progress and response remain distinct', async () => {
  const events = [];
  const pending = send('/documents/upload', options, event => events.push(event));
  const request = FakeRequest.current;
  assert.equal(request.url, 'http://localhost/documents/upload');
  assert.equal(request.method, 'POST');
  assert.equal(request.headers['X-CSRF-Token'], 'synthetic');
  assert.equal(request.body, options.body);
  request.progress(30, 120);
  request.progress(45, 0, false);
  request.progress(120, 120);
  request.upload.dispatchEvent(new Event('load'));
  assert.deepEqual(events, [
    {phase: 'uploading'}, {phase: 'uploading', loaded: 30, total: 120},
    {phase: 'uploading', loaded: 45, total: null}, {phase: 'uploading', loaded: 120, total: 120},
    {phase: 'saving'},
  ]);
  request.respond(200, '{"ok":true,"stored":1}');
  const response = await pending;
  assert.equal(response.ok, true);
  assert.equal(response.headers.get('content-type'), 'application/json');
  assert.deepEqual(await response.json(), {ok: true, stored: 1});
});

test('HTTP errors, login redirects, network errors and cross-origin targets', async () => {
  let pending = send('/documents/upload', options);
  FakeRequest.current.respond(409, '{"retryable":false}');
  let response = await pending;
  assert.equal(response.ok, false);
  assert.equal(response.status, 409);
  assert.deepEqual(await response.json(), {retryable: false});
  pending = send('/documents/upload', options);
  FakeRequest.current.respond(200, '<html>login</html>', 'http://localhost/auth/login');
  response = await pending;
  assert.equal(response.redirected, true);
  assert.equal(await response.text(), '<html>login</html>');
  for (const event of ['error', 'abort', 'timeout']) {
    pending = send('/documents/upload', options);
    FakeRequest.current.dispatchEvent(new Event(event));
    await assert.rejects(pending, /Upload failed/);
  }
  const previous = FakeRequest.current;
  await assert.rejects(send('https://example.invalid/upload', options), /Upload failed/);
  assert.equal(FakeRequest.current, previous);
});

function progressFixture() {
  const elements = Object.fromEntries(['total', 'confirmed', 'active', 'current', 'phase', 'transferred'].map(name => [name, {
    hidden: true, textContent: '', removeAttribute(key) { delete this[key]; },
  }]));
  const root = {hidden: true, querySelector: selector => elements[selector.slice(13, -1)]};
  const progress = createProgress(root, {files: 'files', bytes: 'bytes', preparing: 'Preparing', uploading: 'Uploading', saving: 'Saving'});
  return {root, elements, progress};
}

test('overall progress advances only after acknowledgement, resumes, and resets', () => {
  const {root, elements: e, progress: p} = progressFixture();
  p.start(2, 100, 1, 25);
  assert.equal(root.hidden, false);
  assert.equal(e.total.value, 25);
  assert.equal(e.total.max, 100);
  assert.equal(e.current.value, undefined);
  assert.equal(e.phase.textContent, 'Preparing');
  p.report({phase: 'uploading', loaded: 60, total: 120});
  assert.equal(e.current.value, 60);
  assert.equal(e.current.max, 120);
  assert.equal(e.transferred.textContent, '60 / 120 bytes');
  assert.equal(e.total.value, 25);
  p.report({phase: 'saving'});
  assert.equal(e.current.value, undefined);
  assert.equal(e.phase.textContent, 'Saving');
  assert.equal(e.total.value, 25);
  p.finish();
  assert.equal(e.active.hidden, true);
  assert.equal(e.total.value, 25);
  p.start(2, 100, 1, 25);
  p.report({phase: 'uploading', loaded: 3, total: null});
  assert.equal(e.current.value, undefined);
  p.update(2, 100);
  p.finish();
  assert.equal(e.total.value, 100);
  assert.equal(e.confirmed.textContent, '2 / 2 files · 100 / 100 bytes');
  p.reset();
  assert.equal(root.hidden, true);
  p.start(3, 0, 1, 0);
  assert.equal(e.total.value, 1);
  assert.equal(e.total.max, 3);
});

test('mixed empty files never show completion before the final acknowledgement', () => {
  const {elements: e, progress: p} = progressFixture();
  p.start(3, 100, 0, 0, true);
  assert.equal(e.total.max, 3);
  p.update(2, 100);
  assert.equal(e.total.value, 2);
  assert.equal(e.confirmed.textContent, '2 / 3 files · 100 / 100 bytes');
  p.finish();
  p.start(3, 100, 2, 100, true);
  assert.equal(e.total.value, 2);
  p.report({phase: 'saving'});
  assert.equal(e.total.value, 2);
  p.update(3, 100);
  assert.equal(e.total.value, e.total.max);
  p.reset();
  p.start(2, 100, 1, 25);
  assert.equal(e.total.max, 100);
  assert.equal(e.total.value, 25);
});

function selection(paths) {
  return paths.map(path => ({webkitRelativePath: path, name: path.split('/').pop()}));
}

test('complete selection rejects conflicts even across the 100-file batch boundary', () => {
  const filler = Array.from({length: 99}, (_, i) => 'root/filler-' + i);
  for (const [first, last] of [
    ['root/a.txt', 'root/A.txt'],
    ['root/Reports/a.txt', 'root/reports/b.txt'],
    ['root/a', 'root/a/b.txt'],
    ['root/a/b.txt', 'root/a'],
    ['root/a.txt', 'root\\a.txt'],
    ['root/a.txt', 'root/a.txt'],
  ]) {
    assert.equal(folderSelectionProblem(selection([first, ...filler, last])), 'pathConflict');
  }
  assert.equal(folderSelectionProblem(selection(['root/a', ...filler, 'root/ab/b.txt'])), '');
  assert.equal(folderSelectionProblem(selection(['root/A/a.txt', 'root/A/b.txt', 'other/a.txt'])), '');
  assert.equal(folderSelectionProblem(selection(['root/' + 'é'.repeat(2046)])), 'pathTooLong');
  assert.equal(folderSelectionProblem([{name: 'single.txt'}]), '');
});

test('nonportable or malformed paths in later batches prevent the entire selection', () => {
  const filler = Array.from({length: 100}, (_, i) => 'root/filler-' + i);
  for (const invalid of ['root/CON.txt', 'root/COM\u00b9/a.txt', 'root/a?.txt', 'root/CON .txt',
    'root/a./b.txt', 'root/a\u00a0/b.txt', 'root/../b.txt', 'root//b.txt', 'root/cafe\u0301.txt',
    'root/' + 'é'.repeat(128), 'root/' + 'a/'.repeat(65) + 'b.txt', 'root/a\u007f.txt',
    'root/a\ud800.txt']) {
    assert.equal(folderSelectionProblem(selection([...filler, invalid])), 'invalidPath', invalid);
  }
});

test('portable Unicode paths and exact depth and segment boundaries remain valid', () => {
  const paths = ['root/café.txt', 'root/COM10.txt', 'root/CONSOLE.txt', 'root/a[b].txt',
    'root/' + 'a'.repeat(255), 'root/' + 'a/'.repeat(64) + 'b.txt', 'root/emoji-😀.txt'];
  for (const path of paths) assert.equal(folderSelectionProblem(selection([path])), '', path);
  assert.equal(folderSelectionProblem(selection(['root/' + 'é'.repeat(2046)])), 'pathTooLong');
});

test('Unicode case-fold collisions across batches include filenames, directory aliases and ancestors', () => {
  const filler = Array.from({length: 99}, (_, i) => 'root/filler-' + i);
  for (const [first, last] of [
    ['root/Straße.txt', 'root/STRASSE.txt'],
    ['root/ﬃ.txt', 'root/FFI.txt'],
    ['root/ΟΣ.txt', 'root/οσ.txt'],
    ['root/ẞ.txt', 'root/ss.txt'],
    ['root/Ꭰ.txt', 'root/ꭰ.txt'],
    ['root/Straße/a.txt', 'root/STRASSE/b.txt'],
    ['root/Straße', 'root/STRASSE/child.txt'],
    ['root/STRASSE/child.txt', 'root/Straße'],
  ]) {
    assert.equal(folderSelectionProblem(selection([first, ...filler, last])), 'pathConflict', `${first} / ${last}`);
  }
});

test('case folding preserves distinct dotless I and shared directory spellings', () => {
  const paths = ['root/i.txt', 'root/ı.txt', 'root/İ.txt', 'root/Straße/a.txt',
    'root/Straße/b.txt', 'root/Strass/child.txt'];
  assert.equal(folderSelectionProblem(selection(paths)), '');
});

test('oversized file after the first hundred entries is rejected before upload', () => {
  const files = Array.from({length: 100}, (_, i) => ({name: `f-${i}.txt`, size: 10}));
  const last = {name: 'large.txt', size: 9000, webkitRelativePath: 'root/large.txt'};
  for (const isFolder of [false, true]) {
    assert.equal(uploadSelectionProblem([...files, last], isFolder, 9000), 'fileTooLarge');
    assert.equal(uploadSelectionProblem(files, isFolder, 9000), '');
  }
});

test('request overhead and UTF-8 path bytes match batch calculation at the boundary', () => {
  const file = {name: 'a.txt', size: 100, webkitRelativePath: 'r/é/a.txt'};
  const path = file.webkitRelativePath;
  assert.equal(uploadEntryBytes(file, path), 4216);
  assert.equal(uploadSelectionProblem([file], true, 6264), '');
  assert.equal(uploadSelectionProblem([file], true, 6263), 'fileTooLarge');
  assert.equal(uploadSelectionProblem([file], false, 6244), '');
  assert.equal(uploadSelectionProblem([file], false, 6243), 'fileTooLarge');
  for (const limit of [0, NaN, 1.5, Infinity]) {
    assert.equal(uploadSelectionProblem([file], false, limit), 'uploadLimitInvalid');
  }
});

test('invalid multipart filenames in later batches prevent the entire selection', () => {
  const filler = Array.from({length: 100}, (_, i) => ({name: `f-${i}.txt`, size: 10}));
  for (const name of ['', 'CON.txt', 'LPT9', 'a.', 'a ', 'cafe\u0301.txt', 'a:b',
    'CON.\u2028x', 'LPT1.\u2029', 'a\u0001b', 'a\ud800b', 'é'.repeat(128), 'a\\..\\b']) {
    const file = {name, size: 10, webkitRelativePath: 'root/valid.txt'};
    for (const isFolder of [false, true]) {
      assert.equal(uploadSelectionProblem([...filler, file], isFolder, 9000), 'invalidFilename', name);
    }
  }
});

test('legacy valid filenames are not subjected to stricter folder portability rules', () => {
  for (const name of ['café.txt', 'COM10.txt', 'CON .txt', 'a?.txt', 'a\u00a0',
    'a.\u2028', 'a\u007f.txt', 'a'.repeat(255), 'emoji-😀.txt', 'a\\b.txt']) {
    assert.equal(uploadSelectionProblem([{name, size: 10}], false, 9000), '', name);
  }
});
