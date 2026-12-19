'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/js/audio_output_scan.js'), 'utf8');

function fixture({english = false, saved = '', windows = true, available = true} = {}) {
  const elements = new Map(), pending = [];
  class Option { constructor(text, value) { this.textContent = text; this.value = value; } }
  const node = (id, value = '') => {
    const element = {value, dataset: {}, children: [], events: {},
      get firstChild() {return this.children[0];},
      add(child) { if (!this.children.length) this.value = child.value; this.children.push(child); },
      removeChild(child) { this.children.splice(this.children.indexOf(child), 1); },
      addEventListener(event, callback) { this.events[event] = callback; }
    };
    elements.set(id, element);
    return element;
  };
  node('audio-streamer-app').dataset = {baseUrl: '/audio', windowsAudio: String(windows)};
  const select = node('speaker-select');
  const search = node('speaker-search');
  const manual = node('speaker-device', saved);
  const button = node('speaker-scan');
  const status = node('speaker-scan-status');
  const messages = [];
  vm.runInNewContext(source, {
    document: {documentElement: {lang: english ? 'en' : 'de'},
      getElementById: id => elements.get(id), querySelector: () => null},
    window: {addEventListener() {}}, Option, AbortController,
    setTimeout: (callback, ms) => { if (ms === 300) pending.push(callback); },
    clearTimeout() {},
    fetch: async (url, opts) => {
      messages.push([url, opts.method]);
      return {ok: available, json: async () => available ? {outputs: [
        {id: 'default', label: 'Windows-Systemstandard', driver: 'FFplay', default: true}
      ], updated_at: 1} : {error: 'FFplay (ffplay.exe) was not found.'}};
    }
  });
  return {select, search, manual, button, status, messages, startup: () => pending.shift()()};
}

test('Windows startup scan leaves an explicitly empty output unchanged', async () => {
  const f = fixture();
  await f.startup();
  assert.equal(f.select.value, '');
  assert.equal(f.manual.value, '');
  assert.deepEqual(f.messages, [['/audio/outputs', 'GET']]);
  assert.deepEqual(f.select.children.map(o => [o.value, o.textContent]), [
    ['', 'Keine lokale Wiedergabe'], ['default', 'Windows-Systemstandard']
  ]);
  f.select.value = 'default';
  f.select.events.change();
  assert.equal(f.manual.value, 'default');
  f.select.value = '';
  f.select.events.change();
  await f.button.events.click();
  assert.equal(f.manual.value, '');
});

test('Windows reflects the saved selection without reporting audio merely from discovery', async () => {
  const active = fixture({saved: 'default', english: true});
  await active.startup();
  assert.equal(active.select.value, 'default');
  assert.equal(active.select.children[1].textContent, 'Windows system default');
  const legacy = fixture({saved: 'pulse-previous'});
  await legacy.startup();
  assert.equal(legacy.manual.value, 'pulse-previous');
  const missing = fixture({available: false});
  await missing.startup();
  assert.match(missing.status.textContent, /ffplay\.exe/);
  assert.equal(missing.manual.value, '');
});

test('the existing Linux auto-suggestion remains unchanged', async () => {
  const f = fixture({windows: false});
  await f.startup();
  assert.equal(f.manual.value, 'default');
});


test('a Windows receiver start diagnostic survives routine status refresh and clears on successful retry', async () => {
  const elements = new Map(), pending = [];
  const node = id => {
    if (!elements.has(id)) elements.set(id, {dataset: {}, events: {}, setAttribute() {}, removeAttribute() {},
      querySelectorAll: () => [], addEventListener(event, callback) { this.events[event] = callback; }});
    return elements.get(id);
  };
  node('audio-streamer-app').dataset = {baseUrl: '/audio', windowsAudio: 'true', settings: JSON.stringify({
    sender: {destinations: [], enabled: true}, receiver: {
      enabled: true, virtual_microphone: false, speaker_devices: ['default'], bind: '', port: 5004
    }
  })};
  let fail = true;
  const message = 'FFplay (ffplay.exe) was not found. Restart SimpleOffice after setup.';
  const streamer = fs.readFileSync(path.join(__dirname, '../static/js/audio_streamer.js'), 'utf8');
  vm.runInNewContext(streamer, {
    document: {getElementById: node, querySelector: () => null},
    window: {addEventListener() {}}, AbortController,
    setTimeout: (callback, ms) => { if (ms === 3000) pending.push(callback); },
    clearTimeout() {},
    fetch: async (url, opts) => {
      if (opts.method === 'POST' && fail) return {ok: false, json: async () => ({error: message, code: 'windows_ffplay_missing'})};
      return {ok: true, json: async () => url.endsWith('/status')
        ? {receiver: {running: !fail, state: fail ? 'failed' : 'running'}} : {}};
    }
  });
  await new Promise(resolve => setImmediate(resolve));
  await node('receiver-start').events.click();
  assert.equal(node('stream-status').textContent, message);
  await pending.shift()();
  assert.ok(node('stream-status').textContent.includes(message));
  fail = false;
  await node('receiver-start').events.click();
  assert.ok(!node('stream-status').textContent.includes(message));
});
