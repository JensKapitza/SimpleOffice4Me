const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const test = require('node:test');
const {runInNewContext} = require('node:vm');

const script = readFileSync('static/js/inventory_nfc.js', 'utf8');

function setup(adapter, fetch) {
  const window = new EventTarget();
  if (adapter) window.SimpleOfficeNativeNfc = adapter;
  const readers = [];
  const reading = (serialNumber, message) => Object.assign(new Event('reading'), {serialNumber, message});
  window.NDEFReader = class extends EventTarget {
    constructor() {
      super();
      readers.push(this);
    }
    scan({signal}) {
      this.signal = signal;
    }
  };
  runInNewContext(script, {window, AbortController, Event, setTimeout, clearTimeout, fetch});
  return {window, readers, reading, helper: window.SimpleOfficeInventoryNfc};
}

test('normalizes only hex bytes and rejects URLs, arbitrary text and oversized UIDs', () => {
  const {helper} = setup();
  assert.equal(helper.normalizeUid('04:a2:00:fd'), '04A200FD');
  assert.equal(helper.normalizeUid('00-03-00-FF'), '000300FF');
  assert.equal(helper.normalizeUid('ab'.repeat(32)), 'AB'.repeat(32));
  for (const value of ['A', 'AA:', 'uid:03abc', '04AA|https://test.invalid', 'javascript:1',
    'https://test.invalid', '04a', 'ab'.repeat(33), '', null, 412]) {
    assert.equal(helper.normalizeUid(value), '', String(value));
  }
});

test('reads one browser UID, ignores all NDEF records, and stops polling even if scan is not settled', async () => {
  const {helper, readers, reading} = setup();
  const result = helper.scan({signal: new AbortController().signal});
  let inspected = false;
  const payload = {get records() { inspected = true; return [{data: 'https://test.invalid'}]; }};
  const reader = readers[0];
  reader.dispatchEvent(reading('04:5e:2a:ff', payload));
  reader.dispatchEvent(reading('DEADBEEF', payload));
  assert.equal(await result, '045E2AFF');
  assert.equal(inspected, false);
  assert.equal(reader.signal.aborted, true);
});

test('a browser tag without an ID is rejected and an explicit abort stops browser polling', async () => {
  const {helper, readers, reading} = setup();
  const result = helper.scan({signal: new AbortController().signal});
  readers[0].dispatchEvent(reading('', {records: [{data: 'ABCD'}]}));
  await assert.rejects(result, {code: 'no-id'});
  assert.equal(readers[0].signal.aborted, true);

  const controller = new AbortController();
  const cancelled = helper.scan({signal: controller.signal});
  controller.abort();
  await assert.rejects(cancelled, {code: 'abort'});
  assert.equal(readers[1].signal.aborted, true);
});

test('native scan wins over Web NFC and only its initialized request and first result are accepted', async () => {
  const started = [];
  const stopped = [];
  const {window, readers, helper} = setup({
    start(id) { started.push(id); return 'ok'; },
    stop(id) { stopped.push(id); },
  });
  const send = (requestId, serial, state = 'ok') =>
    window.dispatchEvent(new CustomEvent('simpleoffice:nfc', {detail: {requestId, state, serial}}));
  const one = new AbortController();
  const first = helper.scan({signal: one.signal});
  one.abort();
  await assert.rejects(first, {code: 'abort'});
  const next = helper.scan({signal: new AbortController().signal});
  send(started[0], '1234');
  send(started[1], '04AB');
  send(started[1], 'CDEF');
  assert.equal(await next, '04AB');
  assert.equal(readers.length, 0);
  assert.deepEqual(stopped, started);
});

test('native disabled and browser unsupported return separate failure reasons', async () => {
  const {window, helper} = setup({start() { return 'disabled'; }, stop() {}});
  const signal = new AbortController().signal;
  await assert.rejects(helper.scan({signal}), {code: 'disabled'});
  delete window.SimpleOfficeNativeNfc;
  delete window.NDEFReader;
  await assert.rejects(helper.scan({signal}), {code: 'unavailable'});
});

test('inventory USB field posts only UID, submits no form and never uses a scanned URL', async () => {
  const calls = [];
  const {window} = setup(undefined, (url, options) => {
    calls.push([url, options]);
    return Promise.resolve({ok: true, json: async () => ({matches: []})});
  });
  const nfc = new EventTarget();
  nfc.value = '';
  nfc.focus = () => { nfc.focused = true; };
  nfc.select = () => {};
  const usb = new EventTarget();
  const status = {};
  const form = new EventTarget();
  form.dataset = {};
  form.querySelector = () => ({value: 'test-csrf'});
  const nodes = {'inventory-app': {dataset: {findUrl: '/inventory/find', nfcFindUrl: '/inventory/nfc-find'}}, 'nfc-id': nfc,
    'nfc-keyboard': usb, 'scan-status': status, 'inventory-form': form};
  const document = new EventTarget();
  Object.assign(document, {documentElement: {lang: 'de'}, getElementById: id => nodes[id],
    querySelectorAll: () => [], querySelector: () => null});
  let submits = 0;
  form.addEventListener('submit', () => { submits++; });
  window.SimpleOfficeInventoryNavigation = {};
  runInNewContext(readFileSync('static/js/inventory.js', 'utf8'), {
    window, document, Event, setTimeout, clearTimeout, AbortController,
  });
  const enter = () => {
    const event = Object.assign(new Event('keydown', {cancelable: true}), {key: 'Enter'});
    nfc.dispatchEvent(event);
    return event.defaultPrevented;
  };
  usb.dispatchEvent(new Event('click'));
  assert.equal(nfc.focused, true);
  nfc.value = '00-aa-bb-cd';
  assert.equal(enter(), true);
  assert.equal(nfc.value, '00AABBCD');
  assert.equal(calls.length, 1);
  const [url, request] = calls[0];
  assert.equal(url, '/inventory/nfc-find');
  assert.equal(request.method, 'POST');
  assert.equal(request.headers['X-CSRF-Token'], 'test-csrf');
  assert.deepEqual(JSON.parse(request.body), {uid: '00AABBCD'});
  assert.equal(submits, 0);
  usb.dispatchEvent(new Event('click'));
  nfc.value = 'https://example.invalid/payload';
  assert.equal(enter(), true);
  assert.equal(nfc.value, '00AABBCD');
  assert.equal(calls.length, 1);
  assert.match(status.textContent, /Ungültige ID/);
  assert.equal(submits, 0);
});

test('hiding the inventory ends the active scan without replacing an existing ID', async () => {
  const {helper, readers, reading} = setup();
  class Button extends EventTarget {
    attrs = new Map();
    setAttribute(k, v) { this.attrs.set(k, v); }
    removeAttribute(k) { this.attrs.delete(k); }
  }
  const nfcButton = new Button();
  const field = new EventTarget();
  field.value = 'AABB';
  const page = new EventTarget();
  const statuses = [];
  const writes = [];
  const controls = helper.bindControls({
    nfc: field, nfcButton, page, english: true,
    setStatus(message) { statuses.push(message); },
    duplicateProbe(uid) { writes.push(uid); },
  });
  nfcButton.dispatchEvent(new Event('click'));
  assert.equal(controls.isScanning(), true);
  assert.equal(nfcButton.attrs.get('aria-busy'), 'true');
  page.hidden = true;
  page.dispatchEvent(new Event('visibilitychange'));
  readers[0].dispatchEvent(reading('12:34'));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(controls.isScanning(), false);
  assert.equal(nfcButton.attrs.has('aria-busy'), false);
  assert.match(statuses.at(-1), /cancelled/);
  assert.equal(field.value, 'AABB');
  assert.equal(writes.length, 0);
});

test('an older cached helper leaves the rest of inventory usable without consuming NFC as a submit', () => {
  const window = new EventTarget();
  window.SimpleOfficeInventoryNfc = {normalizeUid() {}, scan() {}};
  window.SimpleOfficeInventoryNavigation = {};
  const document = new EventTarget();
  const field = new EventTarget();
  Object.assign(document, {documentElement: {lang: 'en'}, getElementById: id => ({
    'inventory-app': {dataset: {}}, 'nfc-id': field,
  })[id], querySelectorAll: () => [], querySelector: () => null});
  runInNewContext(readFileSync('static/js/inventory.js', 'utf8'), {
    window, document, Event, setTimeout, clearTimeout, AbortController,
  });
  const enter = Object.assign(new Event('keydown', {cancelable: true}), {key: 'Enter'});
  field.dispatchEvent(enter);
  assert.equal(enter.defaultPrevented, true);
});

test('two controls cannot reserve the NFC reader at the same time', async () => {
  const {helper, readers, reading} = setup();
  const first = helper.scan({signal: new AbortController().signal});
  await assert.rejects(helper.scan({signal: new AbortController().signal}), {code: 'busy'});
  assert.equal(readers.length, 1);
  readers[0].dispatchEvent(reading('ABCD'));
  assert.equal(await first, 'ABCD');
  const second = helper.scan({signal: new AbortController().signal});
  readers[1].dispatchEvent(reading('DEAD'));
  assert.equal(await second, 'DEAD');
});

test('Web NFC errors carry actionable reason codes and release the reader', async () => {
  const {window, helper} = setup();
  for (const [name, code] of [
    ['NotAllowedError', 'denied'], ['SecurityError', 'denied'],
    ['NotSupportedError', 'unavailable'], ['AbortError', 'abort'], ['UnknownError', 'failed'],
  ]) {
    window.NDEFReader = class extends EventTarget {
      scan() { return Promise.reject(Object.assign(new Error('browser fixture'), {name})); }
    };
    await assert.rejects(helper.scan({signal: new AbortController().signal}), {code});
  }
});

test('manual finder cancels delayed requests on explicit click and background without replaying them', async () => {
  const window = new EventTarget();
  const document = new EventTarget();
  const form = new EventTarget();
  form.querySelector = () => ({value: 'fixture-csrf'});
  const uid = new EventTarget();
  uid.value = 'ab:cd';
  uid.focus = () => { uid.focused = true; };
  const scan = new EventTarget();
  const cancel = Object.assign(new EventTarget(), {hidden: true});
  const status = {};
  const results = {rows: [], replaceChildren(...rows) { this.rows = rows; }};
  const panel = {
    dataset: {endpoint: '/inventory/nfc-find', detail: '/inventory/__OBJECT__'},
    querySelector(selector) {
      return {'form': form, '#nfc-find-uid': uid, '[data-nfc-find-scan]': scan,
        '[data-nfc-find-cancel]': cancel, '[data-nfc-find-status]': status,
        '[data-nfc-find-results]': results}[selector];
    },
  };
  Object.assign(document, {documentElement: {lang: 'en'}, getElementById: () => panel});
  const requests = [];
  const fetch = (url, options) => new Promise(resolve => requests.push({url, options, resolve}));
  runInNewContext(script, {window, document, AbortController, Event, setTimeout, clearTimeout, fetch});
  const submit = () => form.dispatchEvent(new Event('submit', {cancelable: true}));
  const settle = async (record) => {
    record.resolve({ok: true, json: async () => ({matches: []})});
    await new Promise(resolve => setImmediate(resolve));
  };
  assert.equal(scan.hidden, true, 'manual lookup does not depend on a native reader');
  assert.equal(submit(), false, 'manual lookup must not navigate');
  assert.equal(cancel.hidden, false);
  cancel.dispatchEvent(new Event('click'));
  assert.equal(uid.focused, true);
  assert.equal(cancel.hidden, true);
  assert.equal(requests[0].options.signal.aborted, true);
  assert.equal(requests[0].url, '/inventory/nfc-find');
  assert.equal(requests[0].options.method, 'POST');
  assert.equal(JSON.parse(requests[0].options.body).uid, 'ABCD');
  await settle(requests[0]);
  assert.match(status.textContent, /lookup cancelled/);
  assert.equal(uid.value, 'ABCD');

  submit();
  document.hidden = true;
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(requests[1].options.signal.aborted, true);
  assert.equal(cancel.hidden, true);
  await settle(requests[1]);
  document.hidden = false;
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(requests.length, 2);
  assert.match(status.textContent, /lookup cancelled/);

  submit();
  assert.equal(requests.length, 3);
  await settle(requests[2]);
  assert.match(status.textContent, /No item has this tag/);
  assert.equal(cancel.hidden, true);
  assert.equal(results.rows.length, 0);
});

test('only a fresh exact no-match can deliberately copy UID into an empty capture draft', async () => {
  const window = new EventTarget();
  const document = new EventTarget();
  const form = new EventTarget();
  form.querySelector = () => ({value: 'fixture-csrf'});
  const uid = Object.assign(new EventTarget(), {value: '00-ff-12-34'});
  const capture = Object.assign(new EventTarget(), {value: 'AABB', focus() { this.focused = true; }});
  const use = Object.assign(new EventTarget(), {hidden: true});
  const scan = new EventTarget(), status = {};
  const results = {replaceChildren() {}};
  const controls = {'form': form, '#nfc-find-uid': uid, '[data-nfc-find-scan]': scan,
    '[data-nfc-find-use]': use, '[data-nfc-find-status]': status, '[data-nfc-find-results]': results};
  const panel = {dataset:{endpoint:'/inventory/nfc-find', detail:'/inventory/__OBJECT__'},
    querySelector: key => controls[key]};
  Object.assign(document, {documentElement:{lang:'en'}, getElementById:key =>
    key === 'inventory-nfc-find' ? panel : key === 'nfc-id' ? capture : null});
  const requests = [];
  const fetch = (url, options) => new Promise(resolve => requests.push({url, options, resolve}));
  class TrustedClick extends Event { get isTrusted() { return true; } }
  runInNewContext(script, {window, document, AbortController, Event, fetch, setTimeout, clearTimeout});
  const tick = () => new Promise(resolve => setImmediate(resolve));
  const find = () => form.dispatchEvent(new Event('submit', {cancelable: true}));
  const resolve = (req, limited) => req.resolve({ok:true,json:async()=>({matches:[],limited})});
  let writes = 0, submits = 0;
  capture.addEventListener('input', () => { writes++; });
  form.addEventListener('submit', () => { submits++; });
  find();
  assert.equal(use.hidden,true);
  resolve(requests[0],false);
  await tick();
  assert.equal(use.hidden,false);
  use.dispatchEvent(new TrustedClick('click'));
  assert.equal(capture.value,'AABB');
  assert.match(status.textContent,/different tag/);
  capture.value='';
  use.dispatchEvent(new Event('click'));
  assert.equal(writes,0,'untrusted click cannot fill draft');
  use.dispatchEvent(new TrustedClick('click'));
  assert.equal(capture.value,'00FF1234');
  assert.equal(capture.focused,true);
  assert.equal(writes,1);
  assert.equal(submits,1);
  assert.equal(requests.length,1);
  assert.equal(use.hidden,true);
  find();
  uid.value='1100';
  uid.dispatchEvent(new Event('input'));
  resolve(requests[1],false);
  await tick();
  assert.equal(use.hidden,true,'stale responses cannot create an offer');
  find();
  resolve(requests[2],true);
  await tick();
  assert.equal(use.hidden,true,'incomplete lookup cannot create an offer');
});

test('typing a tag in the draft cancels an active scan and preserves the manual input', async () => {
  const {helper, readers, reading} = setup();
  const field = new EventTarget();
  field.value = 'AABB';
  const button = Object.assign(new EventTarget(), {setAttribute() {}, removeAttribute() {}});
  const found = [], statuses = [];
  const controls = helper.bindControls({
    nfc: field, nfcButton: button, page: new EventTarget(), english: true,
    setStatus(message, kind) { statuses.push([message, kind]); },
    duplicateProbe(uid) { found.push(uid); },
  });
  button.dispatchEvent(new Event('click'));
  field.value = 'CCDD';
  field.dispatchEvent(new Event('input'));
  readers[0].dispatchEvent(reading('12:34'));
  await new Promise(setImmediate);
  assert.equal(controls.isScanning(), false);
  assert.equal(field.value, 'CCDD');
  assert.deepEqual(found, []);
  assert.equal(readers[0].signal.aborted, true);
  assert.deepEqual(statuses.at(-1), ['NFC scan cancelled.', 'warning']);
  button.dispatchEvent(new Event('click'));
  readers[1].dispatchEvent(reading('55:66'));
  await new Promise(setImmediate);
  assert.equal(field.value, '5566');
  assert.deepEqual(found, ['5566']);
  assert.deepEqual(statuses.at(-1), ['NFC ID entered. Review and save the form.', 'success']);

  button.dispatchEvent(new Event('click'));
  readers[2].dispatchEvent(reading('77:88'));
  field.value = 'EEFF';
  field.dispatchEvent(new Event('input'));
  await new Promise(setImmediate);
  assert.equal(controls.isScanning(), false);
  assert.equal(field.value, 'EEFF', 'typed input wins even if a result just resolved');
  assert.deepEqual(found, ['5566']);
  assert.deepEqual(statuses.at(-1), ['NFC scan cancelled.', 'warning']);
});

test('switching to keyboard mode after a scan resolves keeps the keyboard instructions', async () => {
  const {helper, readers, reading} = setup();
  const field = Object.assign(new EventTarget(), {value: 'AABB', focus() {}, select() {}});
  const button = Object.assign(new EventTarget(), {setAttribute() {}, removeAttribute() {}});
  const keyboard = new EventTarget();
  const found = [], statuses = [];
  const controls = helper.bindControls({
    nfc: field, nfcButton: button, keyboardButton: keyboard, page: new EventTarget(), english: true,
    setStatus(message, kind) { statuses.push([message, kind]); },
    duplicateProbe(uid) { found.push(uid); },
  });
  button.dispatchEvent(new Event('click'));
  readers[0].dispatchEvent(reading('77:88'));
  keyboard.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  assert.equal(controls.isScanning(), false);
  assert.equal(field.value, 'AABB');
  assert.deepEqual(found, []);
  assert.deepEqual(statuses.at(-1), ['Hold the tag to the USB reader. Its ID appears in this field.', 'primary']);
});
