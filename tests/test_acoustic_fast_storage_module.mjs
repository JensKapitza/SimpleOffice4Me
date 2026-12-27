import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const storage = read('static/js/acoustic_media_storage.js');
const codec = read('static/js/acoustic_media_fast.js');
const ui = read('static/js/acoustic_media_share.js');
const template = read('templates/quick_share/index.html');

test('Quick Share loads codec, storage and UI in deferred dependency order', () => {
  const scripts = [...template.matchAll(/filename='js\/(acoustic_media_(?:fast|storage|share)\.js)'\) }}" defer/g)].map(match => match[1]);
  assert.deepEqual(scripts, ['acoustic_media_fast.js', 'acoustic_media_storage.js', 'acoustic_media_share.js']);
  assert.ok(ui.trimEnd().split('\n').length <= 1000);
  assert.ok(storage.trimEnd().split('\n').length <= 1000);
  assert.ok(!ui.includes('async function openSink('));
  assert.doesNotMatch(storage, /fetch\(|XMLHttpRequest|sendBeacon|WebSocket/);
});

test('the actual storage API verifies a memory reception using the real codec', async () => {
  const context = vm.createContext({Blob, Uint8Array, navigator: {}});
  context.window = context;
  vm.runInContext(codec, context);
  vm.runInContext(storage, context);
  const bytes = Uint8Array.of(1, 2, 3);
  const sink = await context.AcousticMediaStorage.openSink({id: new Uint8Array(8), size: bytes.length, count: 1});
  assert.equal(sink.kind, 'memory');
  await sink.write(0, bytes);
  await assert.rejects(sink.toBlob('application/octet-stream'), /digest/);
  assert.equal(await sink.verify(createHash('sha256').update(bytes).digest()), true);
  assert.deepEqual(new Uint8Array(await (await sink.toBlob('application/octet-stream')).arrayBuffer()), bytes);
  await sink.close();
  await assert.rejects(sink.toBlob('application/octet-stream'), /storage-closed/);
});

test('storage does not advertise an API without its codec dependency', () => {
  const context = vm.createContext({window: {}});
  vm.runInContext(storage, context);
  assert.equal(context.window.AcousticMediaStorage, undefined);
});

test('missing storage disables the fast choice and preserves the reliable UI', () => {
  const option = {disabled: false};
  const controls = new Map();
  const control = key => {
    if (!controls.has(key)) controls.set(key, {
      files: [], value: key === '[data-media-profile]' ? 'fast' : '1',
      addEventListener() {}, querySelector: () => option,
    });
    return controls.get(key);
  };
  const panel = {querySelector: control, querySelectorAll: () => []};
  const document = {querySelector: () => panel, documentElement: {lang: 'en'}};
  const window = {AcousticMediaCodec: {LIMIT: 16384}, AcousticMediaFastCodec: {}, addEventListener() {}};
  vm.runInNewContext(ui, {window, document});
  assert.equal(option.disabled, true);
  assert.equal(control('[data-media-profile]').value, 'reliable');
  assert.equal(control('[data-media-receive]').disabled, false);
});
