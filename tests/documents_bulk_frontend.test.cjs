const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../static/js/documents_bulk.js'), 'utf8');

class Element {
  constructor(value = '') {
    this.value = value;
    this.listeners = new Map();
    this.attributes = new Map();
    this.hidden = true;
    this.disabled = false;
    this.style = {};
  }
  setAttribute(key, value) { this.attributes.set(key, value); }
  addEventListener(name, fn) { this.listeners.set(name, fn); }
  fire(name = 'click') { return this.listeners.get(name)?.({stopPropagation() {}}); }
  focus() { this.focused = true; }
}

function page(size, language = 'en') {
  const parts = Object.fromEntries([
    'count', 'status', 'progress', 'progress-bar', 'reload', 'tags', 'folder', 'tags-apply', 'move-apply', 'phasegrid',
  ].map(name => [name, new Element()]));
  parts.tags.value = 'selected-tag';
  parts.folder.value = 'archive/2026';
  const boxes = Array.from({length: size}, (_, i) => {
    const input = new Element('doc-' + i);
    input.checked = true;
    return input;
  });
  const bar = new Element();
  bar.querySelector = selector => parts[selector.slice(11, -1)] || null;
  bar.dataset = {bulkLanguage: language, bulkTagsUrl: '/documents/bulk-tags',
    bulkMoveUrl: '/documents/bulk-move', bulkPhasegridUrl: '/documents/phasegrid/bundle/download',
    bulkPhasegridCsrf: 'fixture-csrf'};
  const requests = [];
  const timers = [];
  let reloaded = 0;
  const downloads = [];
  const listeners = new Map();
  const fetch = (url, options) => new Promise((resolve, reject) => {
    requests.push({url, redirect: options.redirect, headers: options.headers, data: JSON.parse(options.body), signal: options.signal, resolve, reject});
  });
  vm.runInNewContext(script, {
    document: {querySelector: () => bar, querySelectorAll: () => boxes, body: {append() {}},
      createElement: () => ({click() { downloads.push(this.download); }, remove() {}})},
    URL: {createObjectURL: () => 'blob:fixture', revokeObjectURL() {}},
    window: {location: {reload: () => reloaded++}, setTimeout: fn => timers.push(fn),
      addEventListener: (name, fn) => listeners.set(name, fn)},
    fetch, AbortController,
  });
  const tick = () => new Promise(resolve => setImmediate(resolve));
  return {
    parts, bar, boxes, requests, timers, downloads, reloads: () => reloaded,
    hide: () => listeners.get('pagehide')?.(), tick,
    async reply(index, updated, failed) {
      requests[index].resolve({ok: true, json: async () => ({updated, failed})});
      await tick();
    },
    async archive(index, statusCode, fields = {}, size) {
      requests[index].resolve({ok: statusCode === 200, status: statusCode,
        headers: {get: name => name === 'Content-Type' ? 'application/vnd.simpleoffice.phasegrid-bundle' : fields[name]},
        blob: async () => ({size})});
      await tick();
    },
    async drop(index) {
      requests[index].reject(new Error('network lost'));
      await tick();
    },
  };
}

test('confirmed partial result plus lost chunk leaves all outcomes visible and later documents untouched', async () => {
  const p = page(51);
  p.parts['tags-apply'].fire();
  p.parts['move-apply'].fire();
  p.parts['tags-apply'].fire();
  assert.equal(p.requests.length, 1);
  assert.equal(p.requests[0].url, '/documents/bulk-tags');
  assert.equal(p.requests[0].redirect, 'error');
  assert.equal(p.requests[0].data.tags, 'selected-tag');
  assert.equal(p.parts.status.textContent, 'Processing…');
  assert(p.boxes.every(box => box.disabled));
  assert(p.parts.tags.disabled && p.parts.folder.disabled && p.parts['move-apply'].disabled);
  const first = p.requests[0].data.ids;
  await p.reply(0, first.slice(0, 24), [{id: first[24], error: 'private backend detail'}]);
  assert.equal(p.requests.length, 2);
  await p.drop(1);
  assert.equal(p.requests.length, 2);
  assert.match(p.parts.status.textContent, /^24\/51 updated · 1 failed · 25 unconfirmed · 1 not sent/);
  assert.doesNotMatch(p.parts.status.textContent, /private backend detail/);
  assert.equal(p.parts.progress.attributes.get('aria-valuenow'), '98');
  assert.equal(p.parts.reload.hidden, false);
  assert.equal(p.timers.length, 0);
  p.parts['move-apply'].fire();
  assert.equal(p.requests.length, 2);
  p.parts.reload.fire();
  assert.equal(p.reloads(), 1);
});

test('only full confirmation refreshes automatically and keeps second actions locked while it waits', async () => {
  const p = page(2, 'de');
  p.parts['move-apply'].fire();
  await p.reply(0, p.requests[0].data.ids, []);
  assert.equal(p.parts.status.textContent, '2/2 aktualisiert.');
  assert.equal(p.parts.reload.hidden, true);
  p.parts['tags-apply'].fire();
  assert.equal(p.requests.length, 1);
  p.timers[0]();
  assert.equal(p.reloads(), 1);
});

test('a contradictory response cannot report or reload as success', async () => {
  const p = page(26);
  p.parts['move-apply'].fire();
  const ids = p.requests[0].data.ids;
  await p.reply(0, ids, [{id: ids[0]}]);
  assert.match(p.parts.status.textContent, /^0\/26 updated · 25 unconfirmed · 1 not sent/);
  assert.equal(p.requests.length, 1);
  assert.equal(p.timers.length, 0);
  assert.equal(p.parts.reload.hidden, false);
});

test('blank tags and blank folder are correctable without reloading or writing', async () => {
  const p = page(1, 'de');
  p.parts.tags.value = ' , , ';
  p.parts.folder.value = '  ';
  p.parts['tags-apply'].fire();
  assert.match(p.parts.status.textContent, /mindestens ein Tag/);
  assert(p.parts.tags.focused);
  p.parts['move-apply'].fire();
  assert.match(p.parts.status.textContent, /einen Zielordner/);
  assert(p.parts.folder.focused);
  assert(!p.parts['move-apply'].disabled && !p.boxes[0].disabled);
  assert.equal(p.requests.length, 0);
  p.parts.folder.value = 'archiv';
  p.parts['move-apply'].fire();
  await p.reply(0, p.requests[0].data.ids, []);
  assert.equal(p.requests[0].data.folder, 'archiv');
});

test('explicit per-document rejection remains visible without stopping later independent chunks', async () => {
  const p = page(26);
  p.parts['tags-apply'].fire();
  const ids = p.requests[0].data.ids;
  await p.reply(0, ids.slice(0, 24), [{id: ids[24]}]);
  await p.reply(1, p.requests[1].data.ids, []);
  assert.match(p.parts.status.textContent, /^25\/26 updated · 1 failed/);
  assert.doesNotMatch(p.parts.status.textContent, /unconfirmed|not sent/);
  assert.equal(p.parts.reload.hidden, false);
  assert.equal(p.timers.length, 0);
});

test('PhaseGrid sends only selected IDs, then downloads and keeps selection', async () => {
  const p = page(3);
  p.boxes[1].checked = false;
  p.boxes[1].fire('change');
  assert.equal(p.parts.phasegrid.disabled, false);
  p.parts.phasegrid.fire();
  p.parts['move-apply'].fire();
  assert.equal(p.requests.length, 1);
  assert.equal(p.requests[0].url, '/documents/phasegrid/bundle/download');
  assert.equal(p.requests[0].headers['X-CSRF-Token'], 'fixture-csrf');
  assert.deepEqual(p.requests[0].data, {ids: ['doc-0', 'doc-2']});
  await p.archive(0, 200);
  assert.deepEqual(p.downloads, ['simpleoffice.phasegrid-bundle']);
  assert(p.boxes[0].checked && !p.boxes[1].checked && p.boxes[2].checked);
  p.parts.phasegrid.fire();
  await p.archive(1, 409);
  assert.equal(p.downloads.length, 1);
  assert.match(p.parts.status.textContent, /distinct and safe/);
  assert.equal(p.parts.phasegrid.disabled, false);
});

test('leaving during the archive request aborts and cannot download or unlock a newer export', async () => {
  const p = page(2);
  p.parts.phasegrid.fire();
  p.hide();
  assert.equal(p.parts.phasegrid.disabled, false);
  assert.equal(p.requests[0].signal.aborted, true);
  p.parts.phasegrid.fire();
  assert.equal(p.requests.length, 2);
  await p.archive(0, 200);
  assert.equal(p.downloads.length, 0);
  assert.equal(p.parts.phasegrid.disabled, true);
  assert.equal(p.parts.status.textContent, 'Packing selected documents…');
  await p.archive(1, 200);
  assert.deepEqual(p.downloads, ['simpleoffice.phasegrid-bundle']);
  assert.equal(p.parts.phasegrid.disabled, false);
});

test('leaving during blob reading discards a late result without unlocking a document write', async () => {
  const p = page(2);
  p.parts.phasegrid.fire();
  let resolveBlob;
  p.requests[0].resolve({ok: true,
    headers: {get: () => 'application/vnd.simpleoffice.phasegrid-bundle'},
    blob: () => new Promise(resolve => { resolveBlob = resolve; })});
  await p.tick();
  assert.equal(typeof resolveBlob, 'function');
  p.hide();
  assert.equal(p.requests[0].signal.aborted, true);
  p.parts['tags-apply'].fire();
  assert.equal(p.requests.length, 2);
  resolveBlob({});
  await p.tick();
  assert.equal(p.downloads.length, 0);
  assert.equal(p.parts.status.textContent, 'Processing…');
  assert(p.boxes.every(box => box.disabled));
  await p.reply(1, p.requests[1].data.ids, []);
  assert.equal(p.parts.status.textContent, '2/2 updated.');
});

test('late archive rejection after leaving cannot overwrite a new status', async () => {
  const p = page(2);
  p.parts.phasegrid.fire();
  p.hide();
  p.parts.phasegrid.fire();
  await p.drop(0);
  assert.equal(p.parts.status.textContent, 'Packing selected documents…');
  assert.equal(p.parts.phasegrid.disabled, true);
  await p.archive(1, 409);
  assert.match(p.parts.status.textContent, /distinct and safe/);
  assert.equal(p.parts.phasegrid.disabled, false);
});

for (const [language, mode, bytes, size, expected] of [
  ['de', 'chain', '1048576', 471, /Phase: Verkettet.*1\.048\.576 Byte.*471 Byte/],
  ['en', 'raw', '39', 224, /Phase: Uncompressed.*39 bytes.*224 bytes/],
  ['en', '__proto__', '39', 224, /^PhaseGrid archive download requested\.$/],
  ['en', 'chain', '9999999', 224, /^PhaseGrid archive download requested\.$/],
]) {
  test(`PhaseGrid reports only measured, bounded metadata (${language}/${mode}/${bytes})`, async () => {
    const p = page(2, language);
    p.boxes.forEach(box => { box.checked = true; box.fire('change'); });
    p.parts.phasegrid.fire();
    await p.tick();
    await p.archive(0, 200, {'X-PhaseGrid-Mode': mode, 'X-PhaseGrid-Original-Bytes': bytes}, size);
    assert.deepEqual(p.downloads, ['simpleoffice.phasegrid-bundle']);
    assert.match(p.parts.status.textContent, expected);
  });
}
