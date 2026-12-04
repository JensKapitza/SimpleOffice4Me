const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');
const script = readFileSync(process.env.TEST_ANDROID_LIVE_AUDIO_JS || join(__dirname, '../static/js/android_live_audio.js'), 'utf8');

function fixture() {
  const elements = {};
  const docEvents = {};
  const winEvents = {};
  const calls = [];
  let tick;
  let state = {platform: 'android', local_ipv4: '192.168.10.2'};
  const element = key => elements[key] ??= {
    value: '', content: '', textUpdates: 0,
    get textContent() { return this.content; },
    set textContent(value) { this.content = value; this.textUpdates += 1; },
    focus() { this.focused = true; },
  };
  const native = {
    status: () => state,
    startSender: (targets, bitrate) => { calls.push(['send', JSON.stringify(targets), bitrate]); return 'permission'; },
    startReceiver: port => { calls.push(['receive', port]); return 'ok'; },
    testTone: () => { calls.push(['tone']); return 'ok'; },
  };
  element('capture-backend').options = [{value: 'android'}];
  const window = {
    SimpleOfficeNativeAudio: native,
    addEventListener: (key, fn) => { winEvents[key] = fn; },
    setInterval: fn => { tick = fn; },
  };
  window.top = window;
  vm.runInNewContext(script, {window, document: {
    getElementById: element, addEventListener: (key, fn) => { docEvents[key] = fn; },
  }});
  return {element, calls, state: value => { state = value; }, tick: () => tick(),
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
