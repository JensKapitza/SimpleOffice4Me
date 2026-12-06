const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');
const script = readFileSync(process.env.TEST_ANDROID_LIVE_AUDIO_JS || join(__dirname, '../static/js/android_live_audio.js'), 'utf8');

function fixture({denyClipboard = false, writeClipboard, protectedBridge = false} = {}) {
  const elements = {};
  const docEvents = {};
  const winEvents = {};
  const calls = [];
  const clipboard = [];
  let tick;
  let state = {platform: 'android', local_ipv4: '192.168.10.2'};
  const element = key => elements[key] ??= {
    value: '', content: '', textUpdates: 0,
    get textContent() { return this.content; },
    set textContent(value) { this.content = value; this.textUpdates += 1; },
    hidden: true, options: [], handlers: {}, dataset: {copied: 'Adresse kopiert.', manual: 'Kopiere manuell.'},
    focus() { this.focused = true; },
    select() { this.selected = true; },
    replaceChildren(...options) { this.options = options; },
    addEventListener(name, callback) { this.handlers[name] = callback; },
  };
  const native = {
    status: () => state,
    startSender: (targets, bitrate) => { calls.push(['send', JSON.stringify(targets), bitrate]); return 'permission'; },
    startReceiver: port => { calls.push(['receive', port]); return 'ok'; },
    testTone: () => { calls.push(['tone']); return 'ok'; },
  };
  if (protectedBridge) {
    native.protectedSupported = () => true;
    native.protectedReceiver = csrf => { calls.push(['protected', csrf]); return 'ok'; };
  }
  element('capture-backend').options = [{value: 'android'}];
  const window = {
    SimpleOfficeNativeAudio: native,
    addEventListener: (key, fn) => { winEvents[key] = fn; },
    setInterval: fn => { tick = fn; },
  };
  window.top = window;
  vm.runInNewContext(script, {window, Option: function(text, value) { this.text = text; this.value = value; },
    navigator: {clipboard: {async writeText(value) {
      if (writeClipboard) await writeClipboard(value);
      if (denyClipboard) throw Error('Clipboard unavailable');
      clipboard.push(value);
    }}}, document: {
    getElementById: element, querySelector: () => ({content: 'test-csrf'}), addEventListener: (key, fn) => { docEvents[key] = fn; },
  }});
  return {element, calls, clipboard, state: value => { state = value; }, tick: () => tick(),
    signal: message => winEvents['simpleoffice:native-audio-status']({detail: {message}}),
    click(id, trusted = true) {
      docEvents.click({isTrusted: trusted, target: {closest: () => ({id})}, preventDefault() {}, stopImmediatePropagation() {}});
    }};
}

test('empty destination is explained before requesting the microphone', () => {
  const f = fixture();
  f.click('sender-start');
  assert.match(f.element('stream-status').textContent, /Empfängeradresse/);
  assert.equal(f.element('stream-targets').focused, true);
  assert.deepEqual(f.calls, []);
  f.element('stream-targets').value = '192.168.10.2:5004';
  f.click('sender-start', false);
  assert.deepEqual(f.calls, []);
  f.click('sender-start');
  assert.equal(f.calls[0][0], 'send');
  f.tick();
  assert.match(f.element('stream-status').textContent, /Mikrofonzugriff erlauben/);
  f.signal('Mikrofonzugriff nicht erlaubt.');
  assert.match(f.element('stream-status').textContent, /nicht erlaubt/);
});

test('receiver shows assigned address and distinguishes bound from packets arriving', () => {
  const f = fixture();
  f.click('receiver-start');
  assert.deepEqual(f.calls, [['receive', 5004]]);
  f.state({platform: 'android', local_ipv4: '192.168.10.2',
    receiver: {running: true, ready: true, port: 5004, receiving: false}});
  f.tick();
  assert.match(f.element('android-receiver-address').textContent, /192\.168\.10\.2:5004/);
  assert.match(f.element('stream-status').textContent, /wartet auf Audio/);
  f.state({platform: 'android', receiver: {running: true, ready: true, port: 5004, receiving: true}});
  f.tick();
  assert.match(f.element('stream-status').textContent, /RTP-Pakete.*Noch kein dekodiertes Audio/);
  f.state({platform: 'android', receiver: {running: true, ready: true, receiving: true, decoding: true}});
  f.tick();
  assert.match(f.element('stream-status').textContent, /Audio dekodiert.*Ausgabe noch nicht bestätigt/);
  f.state({platform: 'android', receiver: {running: true, ready: true, receiving: true, decoding: true,
    output: true, output_route: 'Bluetooth'}});
  f.tick();
  assert.match(f.element('stream-status').textContent, /Audiodaten an Android-Ausgabe übergeben \(Bluetooth\)/);
  f.state({platform: 'android', last_error: 'Der RTP-Port ist nicht verfügbar.'});
  f.tick();
  assert.match(f.element('stream-status').textContent, /RTP-Port ist nicht verfügbar/);
});

test('local test tone does not start a stream or request a microphone', () => {
  const f = fixture();
  f.click('android-audio-test');
  assert.deepEqual(f.calls, [['tone']]);
  assert.match(f.element('stream-status').textContent, /Testton angefordert/);
});

test('stable audio status and equivalent addresses do not rewrite the live regions', () => {
  const f = fixture();
  const status = f.element('stream-status');
  const address = f.element('android-receiver-address');
  const receiving = {platform: 'android', local_ipv4: '192.168.10.2,192.168.21.8',
    receiver: {running: true, ready: true, port: 5004}};
  f.state(receiving);
  f.tick();
  const first = [status.textUpdates, address.textUpdates];
  assert.ok(first[0] > 0 && first[1] > 0);
  f.tick();
  f.state({...receiving, local_ipv4: '192.168.21.8,192.168.10.2,192.168.10.2'});
  f.tick();
  assert.deepEqual([status.textUpdates, address.textUpdates], first);
  f.state({...receiving, receiver: {...receiving.receiver, receiving: true}});
  f.tick();
  assert.equal(status.textUpdates, first[0] + 1);
  assert.match(status.textContent, /RTP-Pakete kommen an/);
  assert.equal(address.textUpdates, first[1]);
  f.state({...receiving, local_ipv4: '192.168.10.9', receiver: {...receiving.receiver, receiving: true}});
  f.tick();
  assert.equal(status.textUpdates, first[0] + 1);
  assert.equal(address.textUpdates, first[1] + 1);
  assert.match(address.textContent, /192\.168\.10\.9:5004/);
});

test('copies exactly the selected current address only after user action', async () => {
  const f = fixture();
  const choice = f.element('android-receiver-choice');
  const copy = f.element('android-receiver-copy').handlers.click;
  const state = {platform: 'android', local_ipv4: '192.168.10.2,192.168.21.8,999.1.1.1',
    receiver: {ready: true, port: 5004}};
  f.state(state);
  f.tick();
  assert.equal(f.element('android-receiver-copy-tools').hidden, false);
  assert.deepEqual(Array.from(choice.options, row => row.value), ['192.168.10.2:5004', '192.168.21.8:5004']);
  choice.value = '192.168.21.8:5004';
  await copy({isTrusted: false});
  assert.deepEqual(f.clipboard, []);
  await copy({isTrusted: true});
  assert.deepEqual(f.clipboard, ['192.168.21.8:5004']);
  f.state({...state, local_ipv4: '192.168.10.2'});
  await copy({isTrusted: true});
  assert.deepEqual(f.clipboard, ['192.168.21.8:5004']);
  assert.equal(choice.value, '192.168.10.2:5004');
  f.state({...state, receiver: {ready: false}});
  f.tick();
  assert.equal(f.element('android-receiver-copy-tools').hidden, true);
});

test('clipboard denial leaves just the selected address ready for manual copying', async () => {
  const f = fixture({denyClipboard: true});
  f.state({platform: 'android', local_ipv4: '192.168.20.2', receiver: {ready: true, port: 5010}});
  f.tick();
  await f.element('android-receiver-copy').handlers.click({isTrusted: true});
  const manual = f.element('android-receiver-copy-manual');
  assert.equal(manual.value, '192.168.20.2:5010');
  assert.equal(manual.hidden, false);
  assert.ok(manual.focused && manual.selected);
  assert.match(f.element('android-receiver-copy-status').textContent, /manuell/);
  f.state({platform: 'android', receiver: {ready: false}});
  f.tick();
  assert.equal(manual.value, '');
  assert.equal(manual.hidden, true);
});

test('pending clipboard failure never restores a stopped receiver address before the next poll', async () => {
  let rejectWrite;
  const f = fixture({writeClipboard: () => new Promise((_, reject) => { rejectWrite = reject; })});
  f.state({platform: 'android', local_ipv4: '192.168.20.2', receiver: {ready: true, port: 5010}});
  f.tick();
  const pending = f.element('android-receiver-copy').handlers.click({isTrusted: true});
  f.state({platform: 'android', receiver: {ready: false}});
  rejectWrite(Error('Clipboard unavailable'));
  await pending;
  assert.equal(f.element('android-receiver-copy-manual').hidden, true);
  assert.equal(f.element('android-receiver-copy-manual').value, '');
  assert.equal(f.element('android-receiver-copy-tools').hidden, true);
  assert.equal(f.element('android-receiver-copy-status').textContent, '');
});

test('pending clipboard success does not confirm an obsolete address after a network change', async () => {
  let finishWrite;
  const f = fixture({writeClipboard: () => new Promise(resolve => { finishWrite = resolve; })});
  const state = {platform: 'android', local_ipv4: '192.168.20.2', receiver: {ready: true, port: 5010}};
  f.state(state);
  f.tick();
  const pending = f.element('android-receiver-copy').handlers.click({isTrusted: true});
  f.state({...state, local_ipv4: '192.168.20.3'});
  finishWrite();
  await pending;
  assert.deepEqual(f.clipboard, ['192.168.20.2:5010']);
  assert.equal(f.element('android-receiver-choice').value, '192.168.20.3:5010');
  assert.equal(f.element('android-receiver-copy-status').textContent, '');
});

test('protected receiver disclosure opens only the native dialog from a trusted gesture', () => {
  const absent = fixture();
  assert.equal(absent.element('android-protected-audio-pane').hidden, true);
  assert.equal(absent.element('android-protected-audio').handlers.click, undefined);
  const supported = fixture({protectedBridge: true});
  assert.equal(supported.element('android-protected-audio-pane').hidden, false);
  assert.deepEqual(supported.calls, []);
  supported.element('android-protected-audio').handlers.click({isTrusted: false});
  assert.deepEqual(supported.calls, []);
  supported.element('android-protected-audio').handlers.click({isTrusted: true});
  assert.deepEqual(supported.calls, [['protected', 'test-csrf']]);
});


test('protected receiver reports its own state without starting RTP or repeating announcements', () => {
  const f = fixture({protectedBridge: true});
  const notice = f.element('android-protected-audio-status');
  notice.dataset.enabled = 'Geschützter Empfang freigegeben.';
  notice.dataset.disabled = 'Geschützter Empfang aus.';
  notice.dataset.unavailable = 'Empfangsstatus nicht verfügbar.';
  f.state({platform: 'android', protected_receiver_armed: false});
  f.tick();
  assert.equal(notice.textContent, notice.dataset.disabled);
  f.state({platform: 'android', protected_receiver_armed: true});
  f.tick();
  assert.equal(notice.textContent, notice.dataset.enabled);
  const updates = notice.textUpdates;
  f.tick();
  assert.equal(notice.textUpdates, updates);
  assert.match(f.element('stream-status').textContent, /RTP.*Sender aus/);
  f.state({platform: 'blocked'});
  f.tick();
  assert.equal(notice.textContent, notice.dataset.unavailable);
  assert.deepEqual(f.calls, []);
});
