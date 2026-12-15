const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

const source = readFileSync(join(__dirname, '../static/js/android_datalogger_motion.js'), 'utf8');
const stamp = 1_800_000_000_123;
const id = 'a2228a0f-022f-4fa2-9690-c7d807b5e366';

function node(extra = {}) {
  const handlers = {};
  return {
    textContent: '', value: '', dataset: {}, disabled: false, hidden: false,
    setAttribute() {},
    addEventListener(event, callback) { handlers[event] = callback; },
    fire(event, extra) { return handlers[event]?.({isTrusted: true, ...extra}); },
    ...extra,
  };
}

function fixture(screenBridge = {}) {
  const nodes = new Map();
  const element = key => {
    if (!nodes.has(key)) nodes.set(key, node());
    return nodes.get(key);
  };
  const button = node({
    textContent: 'Umgebungslicht (lx)',
    dataset: {motionKind: 'light', unit: 'lx', minimum: '0', maximum: '1000000'},
  });
  const form = element('[data-motion-save]');
  const fields = {kind: node(), value: node(), captured_at_ms: node(), channel_id: node()};
  const channel = fields.channel_id;
  channel.options = [];
  channel.add = option => channel.options.push(option);
  Object.defineProperty(channel, 'selectedOptions', {get: () => channel.options.filter(row => row.value === channel.value)});
  form.elements = {namedItem: key => fields[key]};
  form.action = '/datalogger/android-motion';
  form.querySelector = element;
  element('[data-motion-interval]').value = '5';
  const root = node({
    dataset: {createChannelUrl: form.action + '/channel'},
    querySelector: element,
    querySelectorAll: selector => selector === '[data-motion-kind]' ? [button] : [],
  });
  const document = node({querySelector: () => root});
  let timerId = 0;
  let now = 0;
  const timers = new Map();
  const sent = [];
  const requests = [];
  let immediate = true;
  let saveStatus = 204;
  let slowChannelBody = false;
  let stallWrite = false;
  let releaseWrite;
  let writeSignal;
  const window = node({
    setTimeout(callback, ms) { const key = ++timerId; timers.set(key, [callback, now + ms]); return key; },
    clearTimeout(key) { timers.delete(key); },
    SimpleOfficeAndroid: {...screenBridge, requestMotion(_token, nonce, kind) {
      requests.push(kind);
      if (immediate) window.SimpleOfficeAndroidMotion.result(nonce, kind, 'captured', 13.5, stamp + now);
      return 'pending';
    }},
  });
  window.top = window;
  vm.runInNewContext(source, {
    document, window, AbortController, URLSearchParams, performance: {now: () => now},
    Option: function(textContent, value) { Object.assign(this, node({textContent, value})); },
    fetch: async (url, options) => {
      sent.push({url, fields: Object.fromEntries(options.body)});
      return url.endsWith('/channel')
        ? {status: 201, json: async () => {
          if (slowChannelBody) await new Promise((resolve, reject) => {
            options.signal.addEventListener('abort', () => reject(new Error('aborted')), {once: true});
          });
          return {channel_id: id, name: 'Umgebungslicht', unit: 'lx'};
        }}
        : stallWrite ? new Promise(resolve => {
          writeSignal = options.signal;
          releaseWrite = () => resolve({status: saveStatus});
        }) : {status: saveStatus};
    },
  });
  window.SimpleOfficeAndroidMotion.bind('token', 'nonce', false, false, ['light']);
  const drain = () => new Promise(resolve => setImmediate(resolve));
  return {element, channel, fields, button, requests, sent, window, document, drain,
    async advance(ms) {
      now += ms;
      for (const [key, [callback, when]] of [...timers]) {
        if (when <= now && timers.delete(key)) callback();
      }
      await drain();
    },
    delayReading() { immediate = false; },
    failWrites() { saveStatus = 403; },
    stallChannelBody() { slowChannelBody = true; },
    stallWrite() { stallWrite = true; },
    writeSignal() { return writeSignal; },
    finishWrite() { stallWrite = false; releaseWrite(); },
  };
}

test('quick create preserves the preview, selects canonical unit and does not save the measurement', async () => {
  const f = fixture();
  f.button.fire('click', {isTrusted: false});
  assert.equal(f.requests.length, 0);
  f.button.fire('click');
  assert.equal(f.fields.value.value, '13.5');
  assert.equal(f.fields.captured_at_ms.value, String(stamp));
  await f.element('[data-motion-create]').fire('click');
  assert.equal(f.sent.length, 1);
  assert.equal(f.sent[0].fields.kind, 'light');
  assert.equal(f.sent[0].fields.unit, undefined);
  assert.equal(f.sent[0].fields.value, undefined);
  assert.equal(f.channel.value, id);
  assert.equal(f.fields.value.value, '13.5');
  assert.equal(f.element('button[type="submit"]').disabled, false);
});

test('measurement history submits only the selected identifier through the fixed form', async () => {
  const f = fixture();
  const field = f.element('[data-motion-history-channel]');
  const form = f.element('[data-motion-open-channel]');
  assert.equal(field.disabled, true);
  f.button.fire('click');
  await f.element('[data-motion-create]').fire('click');
  assert.equal(form.hidden, false);
  assert.equal(field.disabled, false);
  assert.equal(field.value, id);
  assert.equal(form.href, undefined);
  f.channel.value = '';
  f.channel.fire('change');
  assert.equal(form.hidden, true);
  assert.equal(field.disabled, true);
  assert.equal(field.value, '');
});

test('recording writes one fresh value per interval and ignores pending results after stop', async () => {
  const f = fixture();
  f.button.fire('click');
  await f.element('[data-motion-create]').fire('click');
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  assert.equal(f.sent.length, 2);
  assert.equal(f.sent[1].fields.channel_id, id);
  assert.equal(f.sent[1].fields.value, '13.5');
  assert.equal(f.sent[1].fields.captured_at_ms, String(stamp));
  await f.advance(5000);
  assert.equal(f.sent.length, 3);
  assert.match(f.element('[data-motion-series-status]').textContent, /Gespeichert: 2/);
  f.delayReading();
  await f.advance(5000);
  f.element('[data-motion-stop]').fire('click');
  f.window.SimpleOfficeAndroidMotion.result('nonce', 'light', 'captured', 99);
  await f.advance(60_000);
  assert.equal(f.sent.length, 3);
  assert.match(f.element('[data-motion-series-status]').textContent, /gestoppt/);
});

test('permission failure stops series without retry; leaving page blocks stale samples', async () => {
  const f = fixture();
  f.button.fire('click');
  await f.element('[data-motion-create]').fire('click');
  f.failWrites();
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  await f.advance(60_000);
  assert.equal(f.sent.length, 2);
  assert.match(f.element('[data-motion-series-status]').textContent, /nicht bestätigt/);
  f.delayReading();
  f.element('[data-motion-run]').fire('click');
  f.document.hidden = true;
  f.document.fire('visibilitychange');
  f.window.SimpleOfficeAndroidMotion.result('nonce', 'light', 'captured', 99);
  await f.advance(60_000);
  assert.equal(f.sent.length, 2);
});

test('cached on-change state neither saves fake samples nor stops an otherwise authorized series', async () => {
  const f = fixture();
  f.button.fire('click');
  await f.element('[data-motion-create]').fire('click');
  f.delayReading();
  f.element('[data-motion-run]').fire('click');
  const native = f.window.SimpleOfficeAndroidMotion;
  for (let i = 0; i < 3; i++) {
    await f.advance(3000);
    native.result('nonce', 'light', 'waiting_change', 42);
    assert.equal(f.sent.length, 1, 'cached value must not be written');
    assert.match(f.element('[data-motion-series-status]').textContent, /Warte auf Änderung.*0/);
    await f.advance(2000);
  }
  native.result('nonce', 'light', 'captured', 44);
  await f.drain();
  assert.equal(f.sent.length, 2);
  assert.equal(f.sent[1].fields.value, '44');
  await f.advance(5000);
  native.result('nonce', 'light', 'timeout', null);
  const attempts = f.requests.length;
  await f.advance(60000);
  assert.equal(f.requests.length, attempts, 'a real timeout still stops the series');
  assert.match(f.element('[data-motion-series-status]').textContent, /Gestoppt/);
});

test('slow channel response body times out without retry or loss of the measurement preview', async () => {
  const f = fixture();
  f.button.fire('click');
  f.stallChannelBody();
  const create = f.element('[data-motion-create]');
  const request = create.fire('click');
  await f.drain();
  assert.equal(create.disabled, true);
  await f.advance(8999);
  assert.equal(create.disabled, true);
  await f.advance(1);
  assert.equal(create.disabled, false);
  await request;
  assert.equal(f.channel.value, '');
  assert.equal(f.fields.value.value, '13.5');
  assert.match(f.element('[data-motion-series-status]').textContent, /nicht bestätigt/);
  assert.equal(f.sent.length, 1);
});

test('leaving the page aborts a pending channel body and discards the old preview', async () => {
  const f = fixture();
  f.button.fire('click');
  f.stallChannelBody();
  const request = f.element('[data-motion-create]').fire('click');
  await f.drain();
  f.document.hidden = true;
  f.document.fire('visibilitychange');
  await request;
  assert.equal(f.channel.value, '');
  assert.equal(f.fields.value.value, '');
  assert.equal(f.sent.length, 1);
});

async function configureScreenTest(f) {
  f.button.fire('click');
  await f.element('[data-motion-create]').fire('click');
  return f.element('[data-motion-keep-awake]');
}

test('a screen hold is opt-in and stops with the right series after navigation', async () => {
  const calls = [];
  const f = fixture({
    requestMotionHoldingScreen(token, nonce, kind, csrf, series) {
      calls.push(['hold', token, nonce, kind, series]);
      f.window.SimpleOfficeAndroidMotion.screenState(nonce, series, true);
      f.window.SimpleOfficeAndroidMotion.result(nonce, kind, 'captured', 13.5);
      return 'pending';
    },
    releaseMotionScreen(token, nonce, series) { calls.push(['release', token, nonce, series]); },
  });
  const box = await configureScreenTest(f);
  assert.equal(box.checked, false);
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  assert.deepEqual(calls, []);
  f.element('[data-motion-stop]').fire('click');
  box.checked = true;
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  assert.deepEqual(calls, [['hold', 'token', 'nonce', 'light', 1]]);
  assert.match(f.element('[data-motion-awake-status]').textContent, /bleibt/);
  f.document.hidden = true;
  f.document.fire('visibilitychange');
  assert.deepEqual(calls.at(-1), ['release', 'token', 'nonce', 1]);
  assert.equal(box.checked, false);
  f.window.SimpleOfficeAndroidMotion.screenState('nonce', 1, true);
  assert.equal(f.element('[data-motion-awake-status]').textContent, '');
});

test('older APK leaves the screen option disabled without stopping recording', async () => {
  const f = fixture();
  const box = await configureScreenTest(f);
  assert.equal(box.disabled, true);
  assert.match(f.element('[data-motion-awake-status]').textContent, /aktuelle Android-APK/);
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  assert.match(f.element('[data-motion-series-status]').textContent, /Gespeichert: 1/);
});

test('a stale display callback cannot change the status of the next recording', async () => {
  const ids = [];
  const f = fixture({
    requestMotionHoldingScreen(token, nonce, kind, csrf, series) {
      ids.push(series);
      f.window.SimpleOfficeAndroidMotion.result(nonce, kind, 'captured', 13.5);
      return 'pending';
    },
    releaseMotionScreen() {},
  });
  const box = await configureScreenTest(f);
  box.checked = true;
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  f.element('[data-motion-stop]').fire('click');
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  assert.deepEqual(ids, [1, 2]);
  f.window.SimpleOfficeAndroidMotion.screenState('nonce', 1, true);
  assert.match(f.element('[data-motion-awake-status]').textContent, /angefragt/);
  f.window.SimpleOfficeAndroidMotion.screenState('nonce', 2, false);
  assert.match(f.element('[data-motion-awake-status]').textContent, /wieder ausgehen/);
});

test('backgrounding aborts a pending sample response; a late receipt cannot restart recording', async () => {
  const f = fixture();
  f.button.fire('click');
  await f.element('[data-motion-create]').fire('click');
  f.stallWrite();
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  assert.equal(f.sent.length, 2, 'one channel plus one reading');
  assert.equal(f.writeSignal().aborted, false);
  f.document.hidden = true;
  f.document.fire('visibilitychange');
  assert.equal(f.writeSignal().aborted, true);
  f.finishWrite(); // Simulate a server that completed the write just before disconnection.
  await f.drain();
  f.document.hidden = false;
  f.document.fire('visibilitychange');
  f.window.SimpleOfficeAndroidMotion.bind('token-new', 'nonce-new', false, false, ['light']);
  await f.advance(60_000);
  assert.equal(f.sent.length, 2, 'no replay and no automatic restart');
  assert.match(f.element('[data-motion-series-status]').textContent, /gestoppt/);
  f.button.fire('click');
  f.channel.value = id;
  f.channel.fire('change');
  f.element('[data-motion-run]').fire('click');
  await f.drain();
  assert.equal(f.sent.length, 3, 'explicit restart writes one fresh sample');
  assert.equal(f.sent[2].fields.captured_at_ms, String(stamp + 60_000));
});
