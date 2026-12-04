const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const test = require('node:test');

const source = readFileSync(process.env.TEST_CAPTURE_INBOX_JS || 'static/js/capture_inbox.js', 'utf8');

function fixture() {
  const elements = new Map();
  const element = () => ({
    events: {}, dataset: {}, children: [], textContent: '', checked: false,
    setAttribute() {},
    appendChild(child) { this.children.push(child); },
    prepend(child) { this.children.unshift(child); },
    addEventListener(event, callback) { this.events[event] = callback; },
    fire(event) { this.events[event]?.(); },
  });
  const get = id => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  get('capture-app').dataset = {uploadUrl: '/inventory/capture/upload', csrf: 'fixture-csrf', maxPhotoBytes: String(12 * 1024 * 1024)};
  get('capture-entries').textContent = '[]';
  const sent = [];
  const holds = new Map();
  let token = 0;
  runInNewContext(source, {
    document: {documentElement: {lang: 'de'}, getElementById: get, createElement: element},
    window: {SimpleOfficeCaptureInboxBatch: {renderBatches() {}}},
    crypto: {getRandomValues(bytes) { return bytes.fill(++token); }},
    FormData: class extends Map { append(key, value) { this.set(key, value); } },
    fetch: async (url, options) => {
      assert.equal(url, '/inventory/capture/upload');
      const body = options.body;
      const name = body.get('photo').name;
      sent.push({name, batch: body.get('batch_id'), consent: body.has('consent_meta')});
      if (holds.has(name)) await holds.get(name).ready;
      return {ok: true, json: async () => ({ok: true, entry: {entry_id: name, batch_id: body.get('batch_id')}})};
    },
  });
  return {
    sent,
    status() { return get('capture-global-status').children.at(-1)?.textContent || ''; },
    newBook() { get('capture-new-book').fire('click'); },
    single() { get('capture-single').fire('click'); },
    consent(checked) {
      get('capture-consent-meta').checked = checked;
      get('capture-consent-meta').fire('change');
    },
    select(...names) {
      const field = get('capture-choose-input');
      field.files = names.map(file => typeof file === 'string' ? {name: file, size: 200} : file);
      field.fire('change');
    },
    hold(name) {
      let release;
      const ready = new Promise(resolve => { release = resolve; });
      holds.set(name, {ready});
      return release;
    },
  };
}

const settle = () => new Promise(resolve => setImmediate(resolve));

test('delayed upload keeps the original book and cannot pick up later consent', async () => {
  const f = fixture();
  f.newBook();
  const resume = f.hold('a-cover');
  f.select('a-cover', 'a-imprint');
  assert.equal(f.sent.length, 1);
  f.newBook();
  f.consent(true);
  f.select('b-cover');
  resume();
  await settle();
  const byName = Object.fromEntries(f.sent.map(row => [row.name, row]));
  assert.equal(f.sent.length, 3);
  assert.ok(byName['a-cover'].batch);
  assert.equal(byName['a-cover'].batch, byName['a-imprint'].batch);
  assert.notEqual(byName['a-cover'].batch, byName['b-cover'].batch);
  assert.equal(byName['a-cover'].consent, false);
  assert.equal(byName['a-imprint'].consent, false);
  assert.equal(byName['b-cover'].consent, true);
});

test('withdrawing consent clears unsent files even when consent is toggled back', async () => {
  const f = fixture();
  f.consent(true);
  f.newBook();
  const resume = f.hold('c-cover');
  f.select('c-cover', 'c-imprint');
  assert.equal(f.sent[0].consent, true);
  f.consent(false);
  f.consent(true);
  f.single();
  resume();
  await settle();
  assert.equal(f.sent.length, 2);
  assert.equal(f.sent[0].batch, f.sent[1].batch);
  assert.equal(f.sent[1].consent, false);
});

test('enabling consent mid-selection does not authorize a queued photo in the same book', async () => {
  const f = fixture();
  f.newBook();
  const resume = f.hold('first');
  f.select('first', 'second');
  f.consent(true);
  resume();
  await settle();
  assert.equal(f.sent.length, 2);
  assert.equal(f.sent[0].batch, f.sent[1].batch);
  assert.deepEqual(f.sent.map(row => row.consent), [false, false]);
});

test('oversized photo stays on device while allowed siblings keep their book', async () => {
  const f = fixture();
  f.newBook();
  f.consent(true);
  f.select('cover', {name: 'full-resolution.png', size: 12 * 1024 * 1024 + 1},
    {name: 'boundary.png', size: 12 * 1024 * 1024});
  await settle();
  assert.deepEqual(f.sent.map(row => row.name), ['cover', 'boundary.png']);
  assert.ok(f.sent[0].batch);
  assert.equal(f.sent[0].batch, f.sent[1].batch);
  assert.match(f.status(), /2 von 3 Fotos gespeichert.*full-resolution.png.*maximal 12 MiB.*kleinere Kopie/);
});

test('successful upload does not hide a failure from an overlapping selection', async () => {
  const f = fixture();
  f.newBook();
  const resume = f.hold('slow-cover');
  f.select('slow-cover');
  f.newBook();
  f.select({name: 'full-resolution.png', size: 12 * 1024 * 1024 + 1}, 'small-cover');
  await settle();
  assert.deepEqual(f.sent.map(row => row.name), ['slow-cover', 'small-cover']);
  assert.notEqual(f.sent[0].batch, f.sent[1].batch);

  resume();
  await settle();
  assert.match(f.status(), /2 von 3 Fotos gespeichert.*full-resolution.png.*maximal 12 MiB/);
});

test('empty photo is reported while a valid sibling is saved in its book', async () => {
  const f = fixture();
  f.newBook();
  f.consent(true);
  f.select({name: 'empty.jpg', size: 0}, 'cover.jpg');
  await settle();
  assert.deepEqual(f.sent.map(row => row.name), ['cover.jpg']);
  assert.ok(f.sent[0].batch);
  assert.equal(f.sent[0].consent, true);
  assert.match(f.status(), /1 von 2 Fotos gespeichert.*empty\.jpg: Foto ist leer/);
});

test('an entirely empty selection of files reports failure without uploading', async () => {
  const f = fixture();
  f.select({name: 'empty.jpg', size: 0});
  await settle();
  assert.deepEqual(f.sent, []);
  assert.match(f.status(), /0 von 1 Fotos gespeichert.*empty\.jpg: Foto ist leer/);
});

test('canceling the picker does not replace the previous failure message', async () => {
  const f = fixture();
  f.select({name: 'empty.jpg', size: 0});
  await settle();
  const previous = f.status();
  f.select();
  await settle();
  assert.match(previous, /Foto ist leer/);
  assert.equal(f.status(), previous);
  assert.deepEqual(f.sent, []);
});
