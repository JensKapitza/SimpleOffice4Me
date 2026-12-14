const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../static/js/document_reader.js'), 'utf8');

class Element {
  constructor() {
    this.listeners = new Map();
    this.classList = new Set(['d-none']);
    this.classList.remove = name => this.classList.delete(name);
    this.style = {};
    this.value = '';
  }
  addEventListener(name, fn) { this.listeners.set(name, fn); }
  fire(name = 'click', event) { return this.listeners.get(name)?.(event); }
  dispatchEvent(event) { this.fire(event.type, event); }
}

function reader({android = true} = {}) {
  const names = ['position', 'error', 'pdf-frame', 'native-pdf', 'pdf-image', 'next', 'prev', 'font-plus', 'add-note'];
  const elements = Object.fromEntries(names.map(name => [name, new Element()]));
  elements['pdf-image'].decode = async () => {};
  const root = new Element();
  root.dataset = {format: 'pdf', documentVersion: 'v1', pageCount: '8', savedLocator: '{}',
    pdfUrl: '/documents/book/preview', progressApi: '/progress'};
  root.querySelector = selector => elements[selector.slice(13, -1)] || null;
  root.querySelectorAll = () => [];
  const win = new Element();
  win.location = new URL('http://localhost:8765/reader');
  win.navigator = {userAgent: android ? 'SimpleOffice4Me-Android/1.0' : 'Desktop'};
  win.innerWidth = 400;
  win.devicePixelRatio = 2;
  const calls = [], writes = [], timers = new Map();
  let active = 0, serial = 0;
  const tick = () => new Promise(resolve => setImmediate(resolve));
  // Match the native two-slot tryAcquire contract, including immediate busy rejection.
  if (android) win.SimpleOfficePdf = {render: (url, page, width) => {
    const call = {url, page, width};
    calls.push(call);
    if (active >= 2) return Promise.reject(new Error('busy'));
    active++;
    return new Promise((resolve, reject) => {
      call.complete = ok => {
        active--;
        if (ok) resolve({dataUrl: 'data:image/jpeg;base64,AAAA'});
        else reject(new Error('render failed'));
      };
    });
  }};
  vm.runInNewContext(script, {
    document: {getElementById: () => root, querySelector: () => null}, window: win, URL, Headers,
    CustomEvent: class { constructor(type, {detail} = {}) { this.type = type; this.detail = detail; } },
    setTimeout: (fn, delay) => { timers.set(++serial, {fn, delay}); return serial; },
    clearTimeout: id => timers.delete(id),
    fetch: async (url, options) => {
      writes.push({url, body: JSON.parse(options.body)});
      return {ok: true, json: async () => ({document_version: 'v1', stale: false})};
    },
  });
  return {elements, calls, writes, tick, async complete(index, ok = true) {
    calls[index].complete(ok);
    await tick();
  }, async save() {
    for (const [id, timer] of [...timers]) {
      if (timer.delay !== 350 || !timers.has(id)) continue;
      timers.delete(id);
      await timer.fn();
    }
  }};
}

test('rapid page navigation never exhausts both native slots and displays only the latest page', async () => {
  const r = reader();
  for (let i = 0; i < 4; i++) r.elements.next.fire();
  await r.tick();
  assert.deepEqual(r.calls.map(c => c.page), [0, 1]);
  assert.equal(r.elements.position.value, '5');
  assert.equal(r.elements['add-note'].disabled, true);
  await r.complete(1);
  assert.deepEqual(r.calls.map(c => c.page), [0, 1, 4]);
  await r.complete(0);
  await r.save();
  assert.deepEqual(r.writes, []);
  assert.equal(r.elements['native-pdf'].classList.has('d-none'), true);
  await r.complete(2);
  await r.save();
  assert.deepEqual(r.writes.map(w => w.body.locator.page), [5]);
  assert.equal(r.elements['native-pdf'].classList.has('d-none'), false);
  assert.equal(r.elements['pdf-frame'].src, undefined);
});

test('a stale render failure releases its slot for the latest page and zoom, without showing an obsolete error', async () => {
  const r = reader();
  r.elements.next.fire();
  r.elements.next.fire();
  r.elements['font-plus'].fire();
  r.elements['font-plus'].fire();
  r.elements.prev.fire();
  await r.tick();
  assert.equal(r.calls.length, 2);
  await r.complete(0, false);
  assert.deepEqual(r.calls.map(c => c.page), [0, 1, 1]);
  assert.equal(Math.round(r.calls[2].width), 960);
  await r.complete(1);
  await r.complete(2);
  await r.save();
  assert.deepEqual(r.writes.map(w => w.body.locator.page), [2]);
  assert.equal(r.elements['pdf-image'].style.width, '120%');
  assert.equal(r.elements.error.classList.has('d-none'), true);
});

test('a failure of the latest queued render does not auto-retry, save or open an iframe; manual retry works', async () => {
  const r = reader();
  r.elements.next.fire();
  r.elements.next.fire();
  await r.complete(0);
  await r.complete(1);
  await r.complete(2, false);
  await r.save();
  assert.equal(r.calls.length, 3);
  assert.equal(r.elements.error.classList.has('d-none'), false);
  assert.equal(r.elements['add-note'].disabled, true);
  assert.equal(r.elements['pdf-frame'].src, undefined);
  assert.deepEqual(r.writes, []);
  r.elements.position.fire('change');
  await r.complete(3);
  await r.save();
  assert.deepEqual(r.writes.map(w => w.body.locator.page), [3]);
  assert.equal(r.elements.error.classList.has('d-none'), true);
});

test('desktop navigation still changes the PDF iframe without native queueing', async () => {
  const r = reader({android: false});
  r.elements.next.fire();
  r.elements.next.fire();
  await r.save();
  assert.equal(new URL(r.elements['pdf-frame'].src).hash, '#page=3');
  assert.deepEqual(r.writes.map(w => w.body.locator.page), [3]);
  assert.deepEqual(r.calls, []);
});
