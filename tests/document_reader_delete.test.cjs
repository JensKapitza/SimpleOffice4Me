const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../static/js/document_reader.js'), 'utf8');

function reader() {
  const requests = [];
  const error = {textContent: '', classList: {remove() {}}};
  const notes = ['/delete/one', '/delete/two'].map(url => {
    const row = {removed: false, remove() { this.removed = true; }};
    const button = {disabled: false, dataset: {readerDeleteNote: url},
      closest: () => row, addEventListener(name, callback) { this.click = callback; }};
    return {row, button};
  });
  const root = {
    dataset: {format: 'pdf', documentVersion: 'v1', savedLocator: '{"page":1}', pageCount: '2'},
    querySelector: selector => selector === '[data-reader-error]' ? error : null,
    querySelectorAll: selector => selector === '[data-reader-delete-note]' ? notes.map(n => n.button) : [],
  };
  vm.runInNewContext(script, {
    document: {getElementById: () => root, querySelector: () => ({content: 'test-csrf'})},
    window: {navigator: {}, addEventListener() {}}, Headers, URL,
    setTimeout() {}, clearTimeout() {},
    fetch: (url, options) => new Promise(resolve => requests.push({url, options, resolve})),
  });
  return {notes, requests, error, reply(index, body, status = 200) {
    requests[index].resolve(new Response(body, {status}));
  }};
}

for (const body of ['null', '{}', '{"ok":false}', '{"ok":1}', '{"ok":"true"}', '<html>login</html>']) {
  test('unconfirmed deletion retains the row and permits a retry: ' + body, async () => {
    const r = reader();
    const {row, button} = r.notes[0];
    const pending = button.click();
    r.reply(0, body);
    await pending;
    assert.equal(row.removed, false);
    assert.equal(button.disabled, false);
    assert.ok(r.error.textContent);
    const retry = button.click();
    r.reply(1, '{"ok":true}');
    await retry;
    assert.equal(row.removed, true);
  });
}

test('deletion locks only the targeted row and sends one authenticated POST per click sequence', async () => {
  const r = reader();
  const first = r.notes[0], second = r.notes[1];
  const pending = first.button.click();
  const duplicate = first.button.click();
  const other = second.button.click();
  assert.equal(first.button.disabled, true);
  assert.equal(second.button.disabled, true);
  assert.deepEqual(r.requests.map(x => x.url), ['/delete/one', '/delete/two']);
  for (const {options} of r.requests) {
    assert.equal(options.method, 'POST');
    assert.equal(options.body, '{}');
    assert.equal(options.headers.get('X-CSRF-Token'), 'test-csrf');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.cache, 'no-store');
  }
  r.reply(1, '{"ok":true}');
  r.reply(0, '{"error":"denied"}', 403);
  await Promise.all([pending, duplicate, other]);
  assert.equal(first.row.removed, false);
  assert.equal(first.button.disabled, false);
  assert.equal(second.row.removed, true);
  assert.equal(r.error.textContent, 'denied');
});
