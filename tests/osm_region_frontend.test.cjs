const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const template = fs.readFileSync(path.join(__dirname, '../templates/admin/osm_address_index.html'), 'utf8');
const start = template.indexOf('  async function updateSize()');
const end = template.indexOf("  select?.addEventListener('change', updateSize);", start);
assert.ok(start >= 0 && end > start);

function createLookup(fetch) {
  const context = {
    select: {value: ''}, size: {textContent: ''}, button: {textContent: 'Download + Index'},
    english: false, endpoint: '/admin/osm-addresses/region-info.json', fetch,
  };
  vm.createContext(context);
  vm.runInContext('let serial = 0;\n' + template.slice(start, end), context);
  return context;
}

test('unselected region makes no request and shows selection hint', async () => {
  const context = createLookup(() => assert.fail('empty region must not be requested'));
  await context.updateSize();
  assert.equal(context.size.textContent, 'Region auswählen, um die Downloadgröße zu ermitteln.');
});

test('selected region requests metadata and updates size', async () => {
  const context = createLookup(async url => {
    assert.equal(url, '/admin/osm-addresses/region-info.json?region=germany');
    return {ok: true, json: async () => ({region: {bytes: 1024, size: '1 KiB'}})};
  });
  context.select.value = 'germany';
  await context.updateSize();
  assert.equal(context.size.textContent, 'Erwartete Downloadgröße: 1 KiB');
  assert.equal(context.button.textContent, 'Download 1 KiB + Index');
});

test('deselecting invalidates an outstanding metadata response', async () => {
  let resolve;
  const context = createLookup(() => new Promise(done => {resolve = done;}));
  context.select.value = 'germany';
  const pending = context.updateSize();
  context.select.value = '';
  await context.updateSize();
  resolve({ok: true, json: async () => ({region: {bytes: 1024, size: '1 KiB'}})});
  await pending;
  assert.equal(context.size.textContent, 'Region auswählen, um die Downloadgröße zu ermitteln.');
});

test('metadata failure keeps a usable page with a diagnostic hint', async () => {
  const context = createLookup(async () => {throw new Error('offline');});
  context.select.value = 'germany';
  await context.updateSize();
  assert.equal(context.size.textContent, 'Downloadgröße konnte vorab nicht bestimmt werden.');
});

function progressFixture(english = false) {
  const start = template.indexOf('  const setText =');
  const end = template.indexOf('  async function updateSize()', start);
  const bar = {value: 0, removeAttribute: name => { assert.equal(name, 'value'); bar.value = null; }};
  const elements = {["osm-progress-bar"]: bar, ["osm-progress-label"]: {}, ["osm-download-status"]: {}};
  const context = {
    document: {getElementById: name => elements[name]}, english, locale: english ? 'en-US' : 'de-DE',
  };
  vm.createContext(context);
  const update = vm.runInContext(template.slice(start, end) + '\nrenderStatus;', context);
  return {update, bar, label: elements['osm-progress-label'], download: elements['osm-download-status']};
}

test('download without known size is indeterminate and keeps the byte counter', () => {
  const p = progressFixture();
  p.update({state: 'downloading', downloaded_bytes: 205, downloaded_size: '205 B', expected_bytes: 0, progress_percent: null});
  assert.equal(p.bar.value, null);
  assert.equal(p.label.textContent, 'Läuft …');
  assert.equal(p.download.textContent, '205 B');
  p.update({state: 'downloading', downloaded_bytes: 205, downloaded_size: '205 B', expected_bytes: 1000, expected_size: '1000 B'});
  assert.equal(p.bar.value, 20.5);
  assert.equal(p.download.textContent, '205 B / 1000 B · 20.5%');
});

test('indexing progress uses parser bytes, not the finished download status', () => {
  const p = progressFixture(true);
  p.update({state: 'indexing', downloaded_bytes: 500, expected_bytes: 500, progress_percent: 100, source_bytes: 0});
  assert.equal(p.bar.value, null);
  assert.equal(p.label.textContent, 'Working…');
  p.update({state: 'indexing', downloaded_bytes: 500, expected_bytes: 500, source_bytes: 500, bytes_processed: 125});
  assert.equal(p.bar.value, 25);
  assert.equal(p.label.textContent, '25%');
});

test('changing region clears the previous size even if the new lookup fails', async () => {
  let reject;
  const context = createLookup(url => url.endsWith('germany')
    ? Promise.resolve({ok: true, json: async () => ({region: {bytes: 1024, size: '1 KiB'}})})
    : new Promise((resolve, fail) => {reject = fail;}));
  context.select.value = 'germany';
  await context.updateSize();
  assert.equal(context.button.textContent, 'Download 1 KiB + Index');
  context.select.value = 'europe';
  const pending = context.updateSize();
  const during = context.button.textContent;
  reject(new Error('offline'));
  await pending;
  assert.equal(during, 'Download + Index');
  assert.equal(context.button.textContent, 'Download + Index');
});

test('unknown size and deselection do not retain another region size', async () => {
  const context = createLookup(async url => ({ok: true, json: async () => ({region: url.endsWith('germany') ? {bytes: 1024, size: '1 KiB'} : {bytes: 0}})}));
  context.english = true;
  context.select.value = 'germany';
  await context.updateSize();
  assert.equal(context.button.textContent, 'Download 1 KiB + index');
  context.select.value = 'europe';
  await context.updateSize();
  assert.equal(context.button.textContent, 'Download + index');
  context.select.value = 'germany';
  await context.updateSize();
  context.select.value = '';
  await context.updateSize();
  assert.equal(context.button.textContent, 'Download + index');
});

test('retry reset replaces stale download bytes with explicit zero', () => {
  const p = progressFixture();
  const status = {state: 'retrying', expected_bytes: 1000, expected_size: '1000 B'};
  p.update({...status, downloaded_bytes: 205, downloaded_size: '205 B'});
  p.update({...status, downloaded_bytes: 0, downloaded_size: 'unbekannt'});
  assert.equal(p.bar.value, 0);
  assert.equal(p.download.textContent, '0 B / 1000 B · 0%');
  p.update({...status, expected_bytes: 0, downloaded_bytes: 0, downloaded_size: 'unbekannt'});
  assert.equal(p.bar.value, null);
  assert.equal(p.download.textContent, '0 B');
});

test('unknown download count with known total is indeterminate in both languages', () => {
  for (const [english, unknownLabel] of [[false, 'Fortschritt unbekannt'], [true, 'Progress unknown']]) {
    const p = progressFixture(english);
    const status = {state: 'retrying', expected_bytes: 1000, expected_size: '1000 B'};
    p.update({...status, downloaded_bytes: 205, downloaded_size: '205 B'});
    assert.equal(p.bar.value, 20.5);
    for (const updates of [{downloaded_bytes: null}, {}]) {
      p.update({...status, ...updates});
      assert.equal(p.bar.value, null);
      assert.equal(p.label.textContent, unknownLabel);
      assert.equal(p.download.textContent, '—');
    }
    p.update({...status, downloaded_bytes: 0});
    assert.equal(p.bar.value, 0);
    assert.equal(p.download.textContent, '0 B / 1000 B · 0%');
  }
});

test('missing download count clears an old byte label', () => {
  const p = progressFixture(true);
  p.update({state: 'retrying', downloaded_bytes: 205, downloaded_size: '205 B'});
  p.update({state: 'retrying'});
  assert.equal(p.download.textContent, '—');
});
