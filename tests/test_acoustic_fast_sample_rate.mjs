import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
function section(start, end) {
  const a = source.indexOf(start), b = source.indexOf(end, a);
  assert.ok(a >= 0 && b > a, start);
  return source.slice(a, b);
}
const helper = source.includes('  function openFastAudioContext(')
  ? section('  function openFastAudioContext(', '  function failure(') : '';
const code = [helper,
  section('  function failure(', '  function supported('),
  section('  send.addEventListener(', '  function showFastResult('),
  section('  receive.addEventListener(', '  resume.addEventListener('),
  section('  async function playProbe(', '  function findProbeLag('),
  section('  if (probeSend) probeSend.addEventListener', '  save.addEventListener('),
].join('\n');

function fixture({deviceRate = 44100, unsupported = false, ignoresRate = false, slow = false} = {}) {
  const handlers = {}, requested = [], rates = [], calls = {closes: 0, microphone: 0, playback: 0, timers: 0};
  const button = name => ({disabled: false, addEventListener(_event, fn) { handlers[name] = fn; }});
  const node = () => ({connect() {}, disconnect() {}, gain: {value: 1}});
  class AudioContext {
    constructor(options) {
      requested.push(options?.sampleRate ?? null);
      if (unsupported && options?.sampleRate) throw Object.assign(Error('unsupported'), {name: 'NotSupportedError'});
      this.sampleRate = ignoresRate ? deviceRate : options?.sampleRate ?? deviceRate;
      this.destination = {};
    }
    async resume() {}
    async close() { calls.closes++; }
    createBuffer(_channels, length, rate) { rates.push(rate); return {getChannelData: () => new Float32Array(length)}; }
    createBufferSource() { return {...node(), start() { calls.playback++; }}; }
    createMediaStreamSource() { return node(); }
    createScriptProcessor() { return node(); }
    createGain() { return node(); }
  }
  const status = {}, track = {readyState: 'live', addEventListener() {}, stop() {}};
  const context = {
    contextType: AudioContext, active: null, preparing: false, previewFile: null, status,
    file: {files: [{size: 3, async arrayBuffer() { return new ArrayBuffer(3); }}]},
    band: {value: 'audible'}, repeat: {value: '1'},
    send: button('send'), receive: button('receive'), probeSend: button('probe-send'), probeListen: button('probe-listen'),
    modeSelect: {value: 'qpsk'}, supported: () => true, isFast: () => !slow,
    fastMode: () => 'qpsk', envComplete: () => true, msg: (_de, en) => en,
    fast: {LIMIT_FAST: 100, profile(rate) { rates.push(rate); return {rate, symbol: 2}; }, probeSamples: () => new Float32Array(2)},
    codec: {LIMIT: 100, profile(rate) { rates.push(rate); return {rate}; }, async frames() { return []; }},
    async sendFast(op) { rates.push(op.ctx.sampleRate); calls.playback++; },
    listenFast() {}, clearResult() {}, schedulePackets() { calls.playback++; },
    navigator: {mediaDevices: {async getUserMedia() { calls.microphone++; return {getTracks: () => [track]}; }}},
    begin() { const op = {sources: new Set()}; context.active = op; return op; },
    finish(op, message) { if (context.active !== op) return; context.active = null; op.ctx?.close(); status.textContent = message; },
    setTimeout() { calls.timers++; return 1; }, clearTimeout() {}, update() {},
  };
  vm.runInNewContext(code, context);
  return {click: name => handlers[name](), requested, rates, calls, status, active: () => context.active};
}

for (const action of ['send', 'receive', 'probe-send', 'probe-listen']) {
  test(action + ' uses a common 48 kHz graph on 44.1/96 kHz default devices', async () => {
    for (const deviceRate of [44100, 96000]) {
      const f = fixture({deviceRate});
      await f.click(action);
      assert.deepEqual(f.requested, [48000]);
      assert.ok(f.rates.length > 0);
      assert.ok(f.rates.every(rate => rate === 48000));
    }
  });
  test(action + ' fails before audio or microphone use if the browser rejects or ignores 48 kHz', async () => {
    for (const options of [{unsupported: true}, {ignoresRate: true}]) {
      const f = fixture(options);
      await f.click(action);
      assert.deepEqual(f.requested, [48000]);
      assert.equal(f.active(), null);
      assert.equal(f.calls.microphone, 0);
      assert.equal(f.calls.playback, 0);
      assert.equal(f.calls.timers, 0);
      assert.equal(f.calls.closes, options.ignoresRate ? 1 : 0);
      assert.match(f.status.textContent, /48 kHz/);
    }
  });
}

test('the reliable profile keeps its existing device-dependent audio context', async () => {
  const f = fixture({deviceRate: 44100, slow: true});
  await f.click('send');
  assert.deepEqual(f.requested, [null]);
  assert.deepEqual(f.rates, [44100]);
});
