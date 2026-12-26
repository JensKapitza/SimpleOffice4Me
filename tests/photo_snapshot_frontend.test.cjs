const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const template = readFileSync(path.join(__dirname, '../templates/documents/_photo_snapshot.html'), 'utf8');
const script = template.split('<script>')[1].split('</script>')[0]
  .replace("{{ 'true' if g.language == 'en' else 'false' }}", 'false')
  .replaceAll('{{ url_for("documents.images") }}', '/documents/images');

function fixture(payload, wantsOcr, initiallySelected = true) {
  const nodes = new Map();
  const previews = [];
  const released = [];
  const paints = [];
  function get(id) {
    if (!nodes.has(id)) nodes.set(id, {
      disabled: false, handlers: {}, clicks: 0,
      addEventListener(type, fn) { this.handlers[type] = fn; },
      removeAttribute(name) { delete this[name]; },
      click() { this.clicks++; },
    });
    return nodes.get(id);
  }
  const form = get('photo-snapshot-form');
  form.action = 'https://office.example/documents/photos/upload';
  form.dataset = {photoDetailsBase: '/documents/'};
  const sourceBytes = Uint8Array.of(255, 216, 255, 224);
  const file = {name:'camera.jpg', size:100, lastModified:0, type:'image/jpeg',
    slice(_start, end, type) { return end === 12 ? {arrayBuffer: async () => sourceBytes.buffer} : {type}; }};
  get('photo-snapshot-preview').getContext = () => ({drawImage(...args) { paints.push(args.slice(1)); }});
  get('photo-snapshot-file').files = initiallySelected ? [file] : [];
  get('photo-snapshot-ocr').checked = wantsOcr;
  get('photo-snapshot-csrf').value = 'fixed-csrf';
  const window = {
    location: {href: 'https://office.example/documents/images', origin: 'https://office.example'},
    listeners: {},
    async createImageBitmap(blob) {
      previews.push(blob.type);
      return {width: 3200, height: 2400, close() { released.push('bitmap'); }};
    },
    addEventListener(type, fn) { this.listeners[type] = fn; },
  };
  const requests = [];
  const fetch = async (url, options) => {
    requests.push({url, options});
    return {ok:payload.ok, status:payload.ok ? 200 : 415, json:async () => payload};
  };
  class FormData extends Map {
    constructor() {
      super();
      if (get('photo-snapshot-ocr').checked && !get('photo-snapshot-ocr').disabled) this.set('run_ocr', '1');
    }
  }
  vm.runInNewContext(script, {document:{getElementById:get, querySelector:() => null},
    window, URL, FormData, fetch});
  return {form, get, window, requests, previews, released, paints, file, submit: () => form.handlers.submit({preventDefault() {}})};
}

test('opt-in camera OCR submits once and opens exactly the photo returned by the server', async () => {
  const f = fixture({ok:true, document_id:'exact-photo', detail_url:'/documents/exact-photo'}, true);
  assert.match(template, /name="run_ocr" value="1"/);
  const first = f.submit();
  const second = f.submit();
  await Promise.all([first,second]);
  assert.equal(f.requests.length, 1);
  assert.equal(f.requests[0].options.body.get('run_ocr'), '1');
  assert.equal(f.requests[0].options.headers['X-CSRF-Token'], 'fixed-csrf');
  assert.equal(f.window.location.href, 'https://office.example/documents/exact-photo');
  assert.match(f.get('photo-snapshot-status').textContent, /Fotodetails/);
  assert.equal(f.get('photo-snapshot-submit').disabled, true);
  f.window.listeners.pageshow({persisted:true});
  for (const id of ['photo-snapshot-file', 'photo-snapshot-submit', 'photo-snapshot-ocr']) {
    assert.equal(f.get(id).disabled, false);
  }
});

test('ordinary snapshot retains gallery return, while opted duplicate opens the existing details without promising OCR success', async () => {
  const payload = {ok:true, duplicate:true, document_id:'exact-photo', detail_url:'/documents/exact-photo'};
  const ordinary = fixture(payload, false);
  await ordinary.submit();
  assert.equal(ordinary.requests[0].options.body.get('run_ocr'), undefined);
  assert.equal(ordinary.window.location.href, '/documents/images');
  const opted = fixture(payload, true);
  await opted.submit();
  assert.equal(opted.window.location.href, 'https://office.example/documents/exact-photo');
  assert.match(opted.get('photo-snapshot-status').textContent, /bereits gespeichert/);
  assert.doesNotMatch(opted.get('photo-snapshot-status').textContent, /Texterkennung abgeschlossen/);
});

test('wrong destination falls back to the gallery and a refused photo permits retry', async () => {
  for (const detail_url of ['https://wrong.example/documents/exact-photo', '/documents/other-photo', undefined]) {
    const f = fixture({ok:true, document_id:'exact-photo', detail_url}, true);
    await f.submit();
    assert.equal(f.window.location.href, '/documents/images');
  }
  const f = fixture({ok:false, error:'Bitte normale Datei auswählen'}, true);
  await f.submit();
  assert.equal(f.window.location.href, 'https://office.example/documents/images');
  assert.match(f.get('photo-snapshot-status').textContent, /normale Datei/);
  for (const id of ['photo-snapshot-file', 'photo-snapshot-submit', 'photo-snapshot-ocr']) {
    assert.equal(f.get(id).disabled, false);
  }
});

test('camera launch and cancellation do not upload, then a confirmed still can be saved', async () => {
  const f = fixture({ok:true}, false, false);
  const input = f.get('photo-snapshot-file');
  const save = f.get('photo-snapshot-submit');
  assert.match(template, /id="photo-snapshot-open" type="button"/);
  assert.equal(save.disabled, true);
  f.get('photo-snapshot-open').handlers.click();
  assert.equal(input.clicks, 1);
  assert.equal(f.requests.length, 0);
  await f.submit();
  assert.equal(f.requests.length, 0);
  assert.equal(save.disabled, true);
  input.files = [f.file];
  await input.handlers.change();
  assert.deepEqual(f.previews, ['image/jpeg']);
  assert.deepEqual(f.paints, [[0, 0, 1600, 1200]]);
  assert.equal(f.get('photo-snapshot-preview').src, undefined);
  assert.equal(f.get('photo-snapshot-preview').hidden, false);
  assert.equal(save.disabled, false);
  assert.equal(f.requests.length, 0);
  await f.submit();
  assert.equal(f.requests.length, 1);
  f.window.listeners.pagehide({persisted:false});
  assert.deepEqual(f.released, ['bitmap']);
  assert.equal(f.get('photo-snapshot-preview').hidden, true);
});

test('unrecognized format and stale selection do not draw a frame or submit', async () => {
  const f = fixture({ok:true}, false, false);
  const input = f.get('photo-snapshot-file');
  const unrelated = Uint8Array.of(1, 2, 3, 4);
  input.files = [{...f.file, slice() { return {arrayBuffer: async () => unrelated.buffer}; }}];
  await input.handlers.change();
  assert.deepEqual(f.previews, []);
  assert.equal(f.get('photo-snapshot-preview').hidden, true);
  input.files = [f.file];
  const pending = input.handlers.change();
  input.files = [];
  await input.handlers.change();
  await pending;
  assert.deepEqual(f.paints, []);
  assert.deepEqual(f.requests, []);
});

test('unavailable preview is distinct from a missing file and never triggers saving', async () => {
  const f = fixture({ok:true}, false, false);
  const input = f.get('photo-snapshot-file');
  const feedback = f.get('photo-snapshot-preview-status');
  const save = f.get('photo-snapshot-submit');
  assert.match(template, /id="photo-snapshot-preview-status"[^>]+role="status"/);
  const decode = f.window.createImageBitmap;
  f.window.createImageBitmap = async () => { throw new Error('test decoder unavailable'); };
  input.files = [f.file];
  await input.handlers.change();
  assert.match(feedback.textContent, /keine Vorschau verfügbar/);
  assert.equal(save.disabled, false);
  assert.equal(f.requests.length, 0);
  f.window.createImageBitmap = decode;
  await input.handlers.change();
  assert.equal(feedback.textContent, '');
  assert.equal(f.get('photo-snapshot-preview').hidden, false);
  input.files = [];
  await input.handlers.change();
  assert.equal(feedback.textContent, '');
  assert.equal(save.disabled, true);
  assert.equal(f.requests.length, 0);
});

test('preview feedback cannot reappear after leaving the page', async () => {
  const f = fixture({ok:true}, false, false);
  const input = f.get('photo-snapshot-file');
  let rejectDecoder;
  f.window.createImageBitmap = () => new Promise((_resolve, reject) => { rejectDecoder = reject; });
  input.files = [f.file];
  const pending = input.handlers.change();
  await new Promise(resolve => setImmediate(resolve));
  f.window.listeners.pagehide({persisted:false});
  rejectDecoder(new Error('test decoder unavailable'));
  await pending;
  assert.equal(f.get('photo-snapshot-preview-status').textContent, '');
  assert.equal(f.requests.length, 0);
});
